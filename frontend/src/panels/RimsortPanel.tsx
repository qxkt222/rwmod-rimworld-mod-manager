/**
 * RimSort panel (FE-3) — ModsConfig.xml generation, uploaded-file compare and
 * load-order analysis.
 *
 * Generation/compare/order results live in `store/rimsort` (legacy kept them in
 * the DOM, so switching tabs must not lose them). The generated XML is also
 * downloaded as `ModsConfig.xml`, exactly like the legacy panel.
 *
 * Anchors are canonical testids: `action-rimsort-generate`,
 * `status-rimsort-output`, `dropzone-rimsort`, `field-rimsort-file`,
 * `status-rimsort-compare`, `action-rimsort-order` and
 * `status-rimsort-order`. The legacy ids are gone.
 */
import { useRef, useState } from "react";

import { toMessage } from "../api/client";
import { LoadingState } from "../components/LoadingState";
import { appendEvent } from "../store/events";
import { useQueueStore } from "../store/queue";
import { useRimsortStore } from "../store/rimsort";
import { notify } from "../store/ui";

function downloadXml(xml: string): void {
  const blob = new Blob([xml], { type: "application/xml" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "ModsConfig.xml";
  anchor.click();
  URL.revokeObjectURL(url);
}

export function RimsortPanel() {
  const xml = useRimsortStore((state) => state.xml);
  const generateStatus = useRimsortStore((state) => state.generateStatus);
  const compare = useRimsortStore((state) => state.compare);
  const compareStatus = useRimsortStore((state) => state.compareStatus);
  const compareError = useRimsortStore((state) => state.error);
  const order = useRimsortStore((state) => state.order);
  const orderStatus = useRimsortStore((state) => state.orderStatus);
  const orderError = useRimsortStore((state) => state.error);

  const fileRef = useRef<HTMLInputElement>(null);
  const [dragOver, setDragOver] = useState(false);

  const handleGenerate = async () => {
    try {
      const generated = await useRimsortStore.getState().generate();
      if (!generated) {
        notify.error("生成失败：未返回 ModsConfig 内容");
        return;
      }
      downloadXml(generated);
      notify.success("已生成并下载 ModsConfig.xml");
    } catch (error) {
      notify.error(`生成失败: ${toMessage(error)}`);
    }
  };

  const compareUploaded = async (file: File) => {
    try {
      await useRimsortStore.getState().compareFile(file);
      const result = useRimsortStore.getState().compare;
      if (result && !result.error) {
        appendEvent(
          "info",
          "system",
          `ModsConfig.xml 对比完成：${result.missing?.length ?? 0} 个缺失`,
        );
      }
    } catch (error) {
      notify.error(`对比失败: ${toMessage(error)}`);
    }
  };

  const handleFileChange = (files: FileList | null) => {
    const file = files?.[0];
    if (file) void compareUploaded(file);
  };

  const handleOrderCheck = async () => {
    try {
      await useRimsortStore.getState().checkOrder();
      const result = useRimsortStore.getState().order;
      if (result) {
        const issues = result.issues ?? [];
        appendEvent(
          "info",
          "system",
          `加载顺序分析完成：${issues.filter((issue) => issue.severity === "error").length} 错误 · ${
            issues.filter((issue) => issue.severity === "warn").length
          } 警告`,
        );
      }
    } catch (error) {
      notify.error(`检查失败: ${toMessage(error)}`);
    }
  };

  const addMissingToQueue = async (workshopId: string) => {
    try {
      await useQueueStore.getState().add([workshopId]);
      notify.success(`已加入队列: ${workshopId}`);
    } catch (error) {
      notify.error(`失败: ${toMessage(error)}`);
    }
  };

  const issues = order?.issues ?? [];
  const errorCount = issues.filter((issue) => issue.severity === "error").length;
  const warnCount = issues.filter((issue) => issue.severity === "warn").length;
  const severityIcon: Record<string, string> = { error: "🔴", warn: "🟡", info: "🔵" };

  const installed = compare?.installed ?? [];
  const missing = compare?.missing ?? [];
  const extra = compare?.extra ?? [];

  return (
    <>
      <header className="panel__head">
        <div className="panel__title">
          RimSort 集成
          <span className="panel__subtitle">ModsConfig.xml · 对比 · 排序</span>
        </div>
        <div className="panel__actions">
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="action-rimsort-order"
            disabled={orderStatus === "loading"}
            onClick={() => void handleOrderCheck()}
          >
            {orderStatus === "loading" ? "检查中..." : "分析排序"}
          </button>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            data-testid="action-rimsort-generate"
            disabled={generateStatus === "loading"}
            onClick={() => void handleGenerate()}
          >
            生成 ModsConfig.xml
          </button>
        </div>
      </header>

      <section className="pane">
        <p className="muted pane__hint">
          从当前已安装 Mod 生成可直接导入 RimWorld 的 ModsConfig.xml。
        </p>
        {xml ? (
          <pre className="code-block" data-testid="status-rimsort-output">
            {xml}
          </pre>
        ) : null}
      </section>

      <section className="pane">
        <div className="section-title">对比 ModsConfig.xml</div>
        <label
          className="file-drop"
          data-testid="dropzone-rimsort"
          data-drag={dragOver ? "true" : "false"}
          onDragOver={(event) => {
            event.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragOver(false);
            const files = event.dataTransfer?.files;
            if (files?.length && fileRef.current) {
              fileRef.current.files = files;
              void compareUploaded(files[0]);
            }
          }}
        >
          <span>拖拽 ModsConfig.xml 到此处，或点击选择</span>
          <input
            ref={fileRef}
            type="file"
            data-testid="field-rimsort-file"
            accept=".xml"
            onChange={(event) => handleFileChange(event.target.files)}
          />
        </label>

        <div className="pane__result" data-testid="status-rimsort-compare">
          {compareStatus === "loading" ? (
            <LoadingState message="正在对比..." testid="status-rimsort-compare-loading" />
          ) : compareStatus === "error" ? (
            <span className="text-error">对比失败: {compareError ?? ""}</span>
          ) : compare?.error ? (
            <span className="text-error">解析失败: {compare.error}</span>
          ) : compare ? (
            <>
              <div className="rs-summary">
                <span className="rs-summary__title">对比结果</span>
                <span className="muted">
                  配置中有 {compare.total_in_config ?? 0} 个 Mod
                </span>
              </div>
              <div className="rs-counts">
                <span className="badge badge--success">✅ 已安装 {installed.length}</span>
                <span className="badge badge--danger">❌ 缺失 {missing.length}</span>
                <span className="badge badge--warn">⚠ 额外 {extra.length}</span>
              </div>
              {missing.length > 0 ? (
                <div className="rs-group">
                  <div className="section-title">缺失的 Mod ({missing.length})</div>
                  <div className="list">
                    {missing.map((packageId, index) => {
                      const detail = compare.missing_details?.[index];
                      const workshopId = detail?.workshop_id ?? "";
                      return (
                        <div className="list-row" key={`${packageId}-${index}`}>
                          <div className="list-row__main">{packageId}</div>
                          {workshopId ? (
                            <span className="list-row__meta">Workshop {workshopId}</span>
                          ) : null}
                          {workshopId ? (
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              data-testid={`action-missing-queue-${workshopId}`}
                              onClick={() => void addMissingToQueue(workshopId)}
                            >
                              加入队列
                            </button>
                          ) : (
                            <span className="muted rs-note">无法解析 Workshop ID</span>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              ) : null}
              {extra.length > 0 ? (
                <div className="rs-group">
                  <div className="section-title">额外安装的 Mod ({extra.length})</div>
                  <div className="list">
                    {extra.map((packageId) => (
                      <div className="list-row" key={packageId}>
                        <div className="list-row__main">{packageId}</div>
                        <span className="badge badge--warn">额外</span>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
            </>
          ) : null}
        </div>
      </section>

      <section className="pane">
        <div className="section-title">排序分析</div>
        <div className="pane__result" data-testid="status-rimsort-order">
          {orderStatus === "loading" ? (
            <LoadingState message="正在分析加载顺序..." testid="status-rimsort-order-loading" />
          ) : orderStatus === "error" ? (
            <span className="text-error">检查失败: {orderError ?? ""}</span>
          ) : order ? (
            <>
              <div className="rs-summary">
                <span className="rs-summary__title">排序分析</span>
                <span className="muted">{order.total_mods ?? 0} 个 Mod</span>
              </div>
              <div className="rs-counts">
                <span
                  className={`badge ${errorCount ? "badge--danger" : "badge--success"}`}
                >
                  {errorCount ? `🔴 ${errorCount} 错误` : "✅ 无错误"}
                </span>
                {warnCount ? (
                  <span className="badge badge--warn">🟡 {warnCount} 警告</span>
                ) : null}
                {!errorCount && !warnCount ? (
                  <span className="badge badge--success">排序看起来不错！</span>
                ) : null}
              </div>
              {issues.length ? (
                <div className="rs-issues">
                  {issues.map((issue, index) => (
                    <div
                      className="issue-row"
                      key={`${issue.severity}-${index}`}
                      data-severity={issue.severity === "error" ? "error" : "warn"}
                    >
                      <span aria-hidden="true">{severityIcon[issue.severity] ?? ""}</span>
                      <span>{issue.message}</span>
                    </div>
                  ))}
                </div>
              ) : (
                <span className="text-success">✅ 未发现排序问题</span>
              )}
              <p className="muted pane__hint pane__hint--footer">
                💡 基于社区规则检测：Harmony 位置、Core/DLC 顺序、已知冲突、重复项。
                <br />
                更详细的排序分析请使用{" "}
                <a href="https://github.com/rimpy-custom/RimPy" target="_blank" rel="noreferrer noopener">
                  RimPy Mod Manager
                </a>
                。
              </p>
            </>
          ) : (
            <span className="muted">点击「分析排序」检测常见问题</span>
          )}
        </div>
      </section>
    </>
  );
}

export default RimsortPanel;
