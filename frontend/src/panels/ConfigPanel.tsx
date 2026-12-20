/**
 * Config panel — paths, SteamCMD probe, multi-instance management and the
 * `.rwmod` transfer bundle.
 *
 * Anchors are canonical testids: `list-instances`, `item-instance-<id>`,
 * `action-instance-activate-<id>`, `action-instance-delete-<id>`,
 * `field-new-instance-*`, `action-add-instance`, `status-config`,
 * `field-steamcmd-path`, `field-mods-dir`, `field-rimworld-dir`,
 * `field-backup-dir`, `field-download-engine`, `field-parallel-connections`,
 * `field-parallel-total-connections`, `field-parallel-jobs`,
 * `field-parallel-exe-path`, `action-save-config`, `action-check-steamcmd`,
 * `status-steamcmd`, `action-export-bundle`, `field-import-bundle`,
 * `field-export-include-*` and `status-transfer`. The legacy ids are gone.
 *
 * The shared config slice owns loading/saving; instance deletion uses the
 * in-app `ConfirmDialog` instead of the legacy native `confirm()`.
 */
import { useCallback, useEffect, useState, type ChangeEvent } from "react";

import { toMessage } from "../api/client";
import type { components } from "../api/generated";
import type { DownloadEngine } from "../api/types";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ErrorState } from "../components/ErrorState";
import { LoadingState } from "../components/LoadingState";
import { useBackupsStore } from "../store/backups";
import { useRefreshOn } from "../store/bus";
import { useConfigStore } from "../store/config";
import { notify } from "../store/ui";

type InstanceInfo = components["schemas"]["InstanceInfo"];

interface ConfigForm {
  steamcmd_path: string;
  mods_dir: string;
  rimworld_dir: string;
  backup_dir: string;
  download_engine: DownloadEngine;
  parallel_connections: string;
  parallel_total_connections: string;
  parallel_jobs: string;
  parallel_exe_path: string;
}

type TextFieldKey =
  | "steamcmd_path"
  | "mods_dir"
  | "rimworld_dir"
  | "backup_dir"
  | "parallel_connections"
  | "parallel_total_connections"
  | "parallel_jobs"
  | "parallel_exe_path";

const EMPTY_FORM: ConfigForm = {
  steamcmd_path: "",
  mods_dir: "",
  rimworld_dir: "",
  backup_dir: "",
  download_engine: "auto",
  parallel_connections: "8",
  parallel_total_connections: "16",
  parallel_jobs: "2",
  parallel_exe_path: "",
};

function toEngine(value: string | undefined): DownloadEngine {
  return value === "parallel" || value === "steamcmd" ? value : "auto";
}

/** Parse a numeric field, falling back to the default and clamping to [min, max]. */
function clampInt(raw: string, fallback: number, min: number, max: number): number {
  const parsed = Number(raw);
  if (raw.trim() === "" || !Number.isFinite(parsed)) return fallback;
  return Math.min(max, Math.max(min, Math.round(parsed)));
}

export function ConfigPanel() {
  const config = useConfigStore((state) => state.config);
  const instances = useConfigStore((state) => state.instances);
  const activeInstanceId = useConfigStore((state) => state.activeInstanceId);
  const status = useConfigStore((state) => state.status);
  const error = useConfigStore((state) => state.error);
  const load = useConfigStore((state) => state.load);
  const save = useConfigStore((state) => state.save);
  const createInstance = useConfigStore((state) => state.createInstance);
  const activateInstance = useConfigStore((state) => state.activateInstance);
  const deleteInstance = useConfigStore((state) => state.deleteInstance);
  const checkSteamcmd = useConfigStore((state) => state.checkSteamcmd);
  const steamcmdCheck = useConfigStore((state) => state.steamcmdCheck);

  const exportBundle = useBackupsStore((state) => state.exportBundle);
  const importBundle = useBackupsStore((state) => state.importBundle);
  const transferring = useBackupsStore((state) => state.transferring);

  const [form, setForm] = useState<ConfigForm>(EMPTY_FORM);
  const [newName, setNewName] = useState("");
  const [newMods, setNewMods] = useState("");
  const [newRimworld, setNewRimworld] = useState("");
  const [includeBackups, setIncludeBackups] = useState(true);
  const [includeSecrets, setIncludeSecrets] = useState(false);
  const [transferStatus, setTransferStatus] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<InstanceInfo | null>(null);

  const refresh = useCallback(() => {
    void load().catch(() => {
      /* the store keeps the error for the status line */
    });
  }, [load]);

  useEffect(() => {
    refresh();
    void checkSteamcmd();
  }, [refresh, checkSteamcmd]);

  useRefreshOn("config", refresh);

  useEffect(() => {
    if (!config) return;
    setForm({
      steamcmd_path: config.steamcmd_path ?? "",
      mods_dir: config.mods_dir ?? "",
      rimworld_dir: config.rimworld_dir ?? "",
      backup_dir: config.backup_dir ?? "",
      download_engine: toEngine(config.download_engine),
      parallel_connections: String(config.parallel_connections ?? 8),
      parallel_total_connections: String(config.parallel_total_connections ?? 16),
      parallel_jobs: String(config.parallel_jobs ?? 2),
      parallel_exe_path: config.parallel_exe_path ?? "",
    });
  }, [config]);

  const patch = (key: TextFieldKey) => (event: ChangeEvent<HTMLInputElement>) =>
    setForm((current) => ({ ...current, [key]: event.target.value }));

  const patchEngine = (event: ChangeEvent<HTMLSelectElement>) =>
    setForm((current) => ({ ...current, download_engine: toEngine(event.target.value) }));

  const onSave = async () => {
    try {
      await save({
        steamcmd_path: form.steamcmd_path,
        mods_dir: form.mods_dir,
        rimworld_dir: form.rimworld_dir,
        backup_dir: form.backup_dir,
        download_engine: form.download_engine,
        parallel_connections: clampInt(form.parallel_connections, 8, 1, 32),
        parallel_total_connections: clampInt(form.parallel_total_connections, 16, 1, 64),
        parallel_jobs: clampInt(form.parallel_jobs, 2, 1, 8),
        parallel_exe_path: form.parallel_exe_path.trim(),
      });
      notify.success("配置已保存");
      void checkSteamcmd();
    } catch (saveError) {
      notify.error(`保存失败: ${toMessage(saveError)}`);
    }
  };

  const onCreateInstance = async () => {
    const modsDir = newMods.trim();
    if (!modsDir) {
      notify.error("请填写 Mods 目录（绝对路径）");
      return;
    }
    const name = newName.trim();
    try {
      await createInstance({
        name: name || undefined,
        mods_dir: modsDir,
        rimworld_dir: newRimworld.trim() || undefined,
      });
      notify.success(`已创建实例 ${name || modsDir}`);
      setNewName("");
      setNewMods("");
      setNewRimworld("");
      void checkSteamcmd();
    } catch (createError) {
      notify.error(`创建失败: ${toMessage(createError)}`);
    }
  };

  const onActivate = async (instance: InstanceInfo) => {
    try {
      await activateInstance(instance.id);
      notify.success(`已切换到实例 ${instance.name}`);
      void checkSteamcmd();
    } catch (activateError) {
      notify.error(`切换失败: ${toMessage(activateError)}`);
    }
  };

  const onConfirmDelete = async () => {
    if (!deleteTarget) return;
    const instance = deleteTarget;
    setDeleteTarget(null);
    try {
      await deleteInstance(instance.id);
      notify.success(`已删除实例 ${instance.name}`);
    } catch (deleteError) {
      notify.error(`删除失败: ${toMessage(deleteError)}`);
    }
  };

  const onExport = async () => {
    setTransferStatus("正在导出...");
    try {
      await exportBundle(includeBackups, includeSecrets);
      setTransferStatus("导出完成");
      notify.success("导出完成");
    } catch (exportError) {
      const message = toMessage(exportError);
      setTransferStatus(`导出失败: ${message}`);
      notify.error(`导出失败: ${message}`);
    }
  };

  const onImport = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setTransferStatus("正在导入...");
    try {
      const message = await importBundle(file);
      setTransferStatus(message);
      notify.success(message);
      refresh();
      void checkSteamcmd();
    } catch (importError) {
      const message = toMessage(importError);
      setTransferStatus(`导入失败: ${message}`);
      notify.error(`导入失败: ${message}`);
    } finally {
      event.target.value = "";
    }
  };

  return (
    <>
      <header className="panel__head">
        <div className="panel__title">
          配置
          <span className="panel__subtitle">路径 · 实例 · 迁移</span>
        </div>
        <div className="panel__actions">
          <button
            type="button"
            className="btn btn-ghost"
            data-testid="action-check-steamcmd"
            onClick={() => void checkSteamcmd()}
          >
            检测 SteamCMD
          </button>
          <button
            type="button"
            className="btn btn-primary"
            data-testid="action-save-config"
            onClick={() => void onSave()}
          >
            保存
          </button>
        </div>
      </header>

      <section className="pane">
        <div className="section-title">游戏实例</div>
        <div className="list" data-testid="list-instances">
          {status === "loading" && instances.length === 0 ? (
            <LoadingState message="加载中..." testid="status-instances-loading" />
          ) : instances.length === 0 ? (
            <div className="pane__note muted">没有配置实例</div>
          ) : (
            instances.map((instance) => {
              const isActive = instance.id === activeInstanceId;
              return (
                <div
                  className="list-row"
                  key={instance.id}
                  data-testid={`item-instance-${instance.id}`}
                >
                  <div className="list-row__main">
                    <div className="row-title">{instance.name}</div>
                    <div className="list-row__meta row-meta">
                      <span className="mono">{instance.id}</span>
                      <span className="row-meta__path">Mods: {instance.mods_dir}</span>
                    </div>
                  </div>
                  <div className="row-actions">
                    {isActive ? (
                      <span className="badge badge--success">当前实例</span>
                    ) : (
                      <>
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          data-testid={`action-instance-activate-${instance.id}`}
                          onClick={() => void onActivate(instance)}
                        >
                          切换
                        </button>
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          data-testid={`action-instance-delete-${instance.id}`}
                          onClick={() => setDeleteTarget(instance)}
                        >
                          删除
                        </button>
                      </>
                    )}
                  </div>
                </div>
              );
            })
          )}
        </div>

        <div className="form-row form-row--fields instance-form">
          <label className="field">
            <span className="field__label">名称</span>
            <input
              data-testid="field-new-instance-name"
              type="text"
              placeholder="例如：测试环境"
              value={newName}
              onChange={(event) => setNewName(event.target.value)}
            />
          </label>
          <label className="field">
            <span className="field__label">Mods 目录</span>
            <input
              data-testid="field-new-instance-mods"
              type="text"
              placeholder="D:/RimWorld2/Mods"
              value={newMods}
              onChange={(event) => setNewMods(event.target.value)}
            />
          </label>
          <label className="field">
            <span className="field__label">游戏目录</span>
            <input
              data-testid="field-new-instance-rimworld"
              type="text"
              placeholder="D:/RimWorld2"
              value={newRimworld}
              onChange={(event) => setNewRimworld(event.target.value)}
            />
          </label>
          <button
            type="button"
            className="btn btn-ghost"
            data-testid="action-add-instance"
            onClick={() => void onCreateInstance()}
          >
            新建实例
          </button>
        </div>
        <p className="muted pane__hint">新增实例时路径需为绝对路径。</p>
      </section>

      <section className="pane">
        <div className="section-title">路径配置</div>
        <div className="pane__result" data-testid="status-config">
          {config ? (
            <div className="kv-list">
              <div className="kv">
                <span className="kv__key">SteamCMD:</span>
                <span className="kv__value mono">{config.steamcmd_path}</span>
                <span
                  className={`badge ${
                    config.steamcmd_exists ? "badge--success" : "badge--danger"
                  }`}
                >
                  {config.steamcmd_exists ? "已找到" : "未找到"}
                </span>
              </div>
              <div className="kv">
                <span className="kv__key">Mods 目录:</span>
                <span className="kv__value mono">{config.mods_dir}</span>
                <span
                  className={`badge ${
                    config.mods_dir_exists ? "badge--success" : "badge--danger"
                  }`}
                >
                  {config.mods_dir_exists ? "已找到" : "未找到"}
                </span>
              </div>
              <div className="kv">
                <span className="kv__key">游戏目录:</span>
                <span className="kv__value mono">{config.rimworld_dir}</span>
              </div>
              <div className="kv">
                <span className="kv__key">备份目录:</span>
                <span className="kv__value mono">{config.backup_dir || "未设置"}</span>
              </div>
            </div>
          ) : status === "error" ? (
            <ErrorState
              message={`加载失败: ${error ?? "未知错误"}`}
              onRetry={refresh}
              testid="status-config-error"
            />
          ) : (
            <LoadingState message="加载中..." testid="status-config-loading" />
          )}
        </div>

        <div className="form-grid">
          <label className="field">
            <span className="field__label">SteamCMD 路径</span>
            <input
              data-testid="field-steamcmd-path"
              type="text"
              value={form.steamcmd_path}
              onChange={patch("steamcmd_path")}
            />
          </label>
          <label className="field">
            <span className="field__label">Mods 目录</span>
            <input
              data-testid="field-mods-dir"
              type="text"
              value={form.mods_dir}
              onChange={patch("mods_dir")}
            />
          </label>
          <label className="field">
            <span className="field__label">游戏目录</span>
            <input
              data-testid="field-rimworld-dir"
              type="text"
              value={form.rimworld_dir}
              onChange={patch("rimworld_dir")}
            />
          </label>
          <label className="field">
            <span className="field__label">备份目录</span>
            <input
              data-testid="field-backup-dir"
              type="text"
              value={form.backup_dir}
              onChange={patch("backup_dir")}
            />
          </label>
          <label className="field">
            <span className="field__label">下载引擎</span>
            <select
              data-testid="field-download-engine"
              value={form.download_engine}
              onChange={patchEngine}
            >
              <option value="auto">自动：并行引擎，失败回退 SteamCMD</option>
              <option value="parallel">并行引擎</option>
              <option value="steamcmd">SteamCMD</option>
            </select>
          </label>
          <label className="field">
            <span className="field__label">并行连接数（每 Mod）</span>
            <input
              data-testid="field-parallel-connections"
              type="number"
              min={1}
              max={32}
              value={form.parallel_connections}
              onChange={patch("parallel_connections")}
            />
          </label>
          <label className="field">
            <span className="field__label">最大总连接数</span>
            <input
              data-testid="field-parallel-total-connections"
              type="number"
              min={1}
              max={64}
              value={form.parallel_total_connections}
              onChange={patch("parallel_total_connections")}
            />
          </label>
          <label className="field">
            <span className="field__label">并发 Mod 数</span>
            <input
              data-testid="field-parallel-jobs"
              type="number"
              min={1}
              max={8}
              value={form.parallel_jobs}
              onChange={patch("parallel_jobs")}
            />
          </label>
          <label className="field">
            <span className="field__label">并行下载器路径</span>
            <input
              data-testid="field-parallel-exe-path"
              type="text"
              placeholder="留空 = 使用内置下载器"
              value={form.parallel_exe_path}
              onChange={patch("parallel_exe_path")}
            />
          </label>
        </div>

        <div className="pane__note" data-testid="status-steamcmd">
          {steamcmdCheck === null ? (
            <span className="badge badge--muted">检测中...</span>
          ) : steamcmdCheck.ok ? (
            <span className="badge badge--success">
              {steamcmdCheck.msg || "检测通过"}
            </span>
          ) : (
            <span className="badge badge--danger">
              {steamcmdCheck.msg || "检测失败"}
            </span>
          )}
        </div>
      </section>

      <section className="pane">
        <div className="section-title">一键迁移</div>
        <p className="muted pane__hint">
          将配置档案、备份、标签与设置打包为 <code>.rwmod</code> 文件，可跨机器迁移。
        </p>
        <div className="form-row">
          <button
            type="button"
            className="btn btn-ghost"
            data-testid="action-export-bundle"
            disabled={transferring}
            onClick={() => void onExport()}
          >
            导出 .rwmod
          </button>
          <label className="btn btn-ghost file-button" data-testid="action-import-bundle">
            导入 .rwmod
            <input
              className="hidden-input"
              type="file"
              data-testid="field-import-bundle"
              accept=".rwmod"
              onChange={(event) => void onImport(event)}
            />
          </label>
        </div>
        <label className="check-label">
          <input
            type="checkbox"
            data-testid="field-export-include-backups"
            checked={includeBackups}
            onChange={(event) => setIncludeBackups(event.target.checked)}
          />
          导出时包含备份文件
        </label>
        <label className="check-label">
          <input
            type="checkbox"
            data-testid="field-export-include-secrets"
            checked={includeSecrets}
            onChange={(event) => setIncludeSecrets(event.target.checked)}
          />
          包含 Steam API 密钥（仅限自己迁移用，打包分享时勿勾选）
        </label>
        <div className="panel__note" data-testid="status-transfer">
          {transferStatus}
        </div>
      </section>

      <ConfirmDialog
        open={deleteTarget !== null}
        name="instance-delete"
        title="删除实例"
        message={
          deleteTarget
            ? `确定删除实例 “${deleteTarget.name}” 吗？该实例的配置将被移除，mod 文件不会被删除。`
            : ""
        }
        confirmLabel="删除"
        danger
        onConfirm={() => void onConfirmDelete()}
        onCancel={() => setDeleteTarget(null)}
      />
    </>
  );
}

export default ConfigPanel;
