/**
 * Tags panel — tag list, per-tag mod folders and (new in the React rewrite)
 * create / rename / delete management.
 *
 * Anchors are canonical testids: `list-tags`, `item-tag-<tag>`,
 * `status-tags-detail`, `field-tag-folder`, `field-tag-name`,
 * `action-tag-add`, `field-tag-rename`, `action-tag-rename` and
 * `action-tag-delete`. The legacy ids/classes are gone.
 */
import { useCallback, useEffect, useState } from "react";

import { toMessage } from "../api/client";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { EmptyState } from "../components/EmptyState";
import { ErrorState } from "../components/ErrorState";
import { LoadingState } from "../components/LoadingState";
import { useRefreshOn } from "../store/bus";
import { useTagsStore } from "../store/tags";
import { notify } from "../store/ui";

export function TagsPanel() {
  const tags = useTagsStore((state) => state.tags);
  const detail = useTagsStore((state) => state.detail);
  const status = useTagsStore((state) => state.status);
  const detailStatus = useTagsStore((state) => state.detailStatus);
  const error = useTagsStore((state) => state.error);
  const mutating = useTagsStore((state) => state.mutating);
  const load = useTagsStore((state) => state.load);
  const loadDetail = useTagsStore((state) => state.loadDetail);
  const clearDetail = useTagsStore((state) => state.clearDetail);
  const addTag = useTagsStore((state) => state.addTag);
  const removeTag = useTagsStore((state) => state.removeTag);
  const renameTag = useTagsStore((state) => state.renameTag);

  const [folder, setFolder] = useState("");
  const [newTag, setNewTag] = useState("");
  const [renameTo, setRenameTo] = useState("");
  const [deleteOpen, setDeleteOpen] = useState(false);

  const refresh = useCallback(() => {
    void load().catch(() => {
      /* the store keeps the error for the ErrorState */
    });
  }, [load]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  useRefreshOn("tags", refresh);

  const selectTag = async (tag: string) => {
    setRenameTo(tag);
    try {
      await loadDetail(tag);
    } catch (detailError) {
      notify.error(`读取标签失败: ${toMessage(detailError)}`);
    }
  };

  const onCreate = async () => {
    const targetFolder = folder.trim();
    const tag = newTag.trim();
    if (!targetFolder || !tag) {
      notify.error("请填写 Mod 文件夹与标签名");
      return;
    }
    try {
      await addTag(targetFolder, tag);
      notify.success(`已添加标签 #${tag}`);
      setNewTag("");
    } catch (createError) {
      notify.error(`添加失败: ${toMessage(createError)}`);
    }
  };

  const onRename = async () => {
    if (!detail) return;
    const next = renameTo.trim();
    if (!next) {
      notify.error("请输入新的标签名");
      return;
    }
    try {
      const count = await renameTag(detail.tag, next);
      notify.success(`已重命名标签 #${detail.tag} → #${next}（${count} 个 Mod）`);
      setRenameTo(next);
    } catch (renameError) {
      notify.error(`重命名失败: ${toMessage(renameError)}`);
    }
  };

  const onDelete = async () => {
    if (!detail) return;
    const target = detail;
    setDeleteOpen(false);
    try {
      for (const modFolder of target.folders) {
        await removeTag(modFolder, target.tag);
      }
      clearDetail();
      setRenameTo("");
      notify.success(`已删除标签 #${target.tag}`);
    } catch (deleteError) {
      notify.error(`删除失败: ${toMessage(deleteError)}`);
    }
  };

  return (
    <>
      <header className="panel__head">
        <div className="panel__title">
          Mod 标签
          <span className="panel__subtitle">{tags.length} 个</span>
        </div>
      </header>

      <div className="toolbar toolbar--fields">
        <label className="field">
          <span className="field__label">Mod 文件夹</span>
          <input
            data-testid="field-tag-folder"
            type="text"
            placeholder="例如：CoolModFolder"
            value={folder}
            onChange={(event) => setFolder(event.target.value)}
          />
        </label>
        <label className="field">
          <span className="field__label">标签名</span>
          <input
            data-testid="field-tag-name"
            type="text"
            placeholder="例如：combat"
            value={newTag}
            onChange={(event) => setNewTag(event.target.value)}
          />
        </label>
        <button
          type="button"
          className="btn btn-primary btn-sm"
          data-testid="action-tag-add"
          disabled={mutating}
          onClick={() => void onCreate()}
        >
          添加标签
        </button>
      </div>

      <div className="list" data-testid="list-tags">
        {status === "loading" && tags.length === 0 ? (
          <LoadingState message="加载中..." testid="status-tags-loading" />
        ) : status === "error" && tags.length === 0 ? (
          <ErrorState
            message={`Error: ${error ?? "加载失败"}`}
            onRetry={refresh}
            testid="status-tags-error"
          />
        ) : tags.length === 0 ? (
          <EmptyState title="No tags yet" testid="status-tags-empty" />
        ) : (
          tags.map((entry) => {
            const selected = detail?.tag === entry.tag;
            return (
              <div
                key={entry.tag}
                className="list-row tag-row"
                data-testid={`item-tag-${entry.tag}`}
                data-selected={selected ? "true" : "false"}
                data-active={selected ? "1" : "0"}
                role="button"
                tabIndex={0}
                onClick={() => void selectTag(entry.tag)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    void selectTag(entry.tag);
                  }
                }}
              >
                <span className="list-row__main tag-row__name">#{entry.tag}</span>
                <span className="list-row__meta">{entry.count ?? 0} mods</span>
              </div>
            );
          })
        )}
      </div>

      <section className="pane">
        <div className="section-head">
          <span className="section-title">标签详情</span>
          <div className="row-actions">
            <input
              className="input input--sm"
              data-testid="field-tag-rename"
              type="text"
              placeholder="新的标签名"
              aria-label="重命名当前标签"
              value={renameTo}
              disabled={!detail}
              onChange={(event) => setRenameTo(event.target.value)}
            />
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              data-testid="action-tag-rename"
              disabled={!detail || mutating}
              onClick={() => void onRename()}
            >
              重命名
            </button>
            <button
              type="button"
              className="btn btn-danger btn-sm"
              data-testid="action-tag-delete"
              disabled={!detail || mutating}
              onClick={() => setDeleteOpen(true)}
            >
              删除标签
            </button>
          </div>
        </div>

        <div className="pane__result" data-testid="status-tags-detail">
          {detailStatus === "loading" ? (
            <LoadingState message="加载中..." testid="status-tag-detail-loading" />
          ) : detail ? (
            <>
              <div className="detail-head">
                <span className="detail-head__name">#{detail.tag}</span>
                <span className="badge badge--info">{detail.folders.length} mods</span>
              </div>
              {detail.folders.length === 0 ? (
                <div className="muted">None</div>
              ) : (
                <div className="list list--nested">
                  {detail.folders.map((modFolder) => (
                    <div className="list-row" key={modFolder}>
                      <span className="mono list-row__main">{modFolder}</span>
                    </div>
                  ))}
                </div>
              )}
            </>
          ) : (
            <div className="muted">点击标签查看 Mod 列表</div>
          )}
        </div>
      </section>

      <ConfirmDialog
        open={deleteOpen}
        name="tag-delete"
        title="删除标签"
        message={
          detail
            ? `删除标签 #${detail.tag}？将从 ${detail.folders.length} 个 Mod 上移除。`
            : ""
        }
        confirmLabel="删除"
        danger
        onConfirm={() => void onDelete()}
        onCancel={() => setDeleteOpen(false)}
      />
    </>
  );
}

export default TagsPanel;
