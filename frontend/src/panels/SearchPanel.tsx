/**
 * Search panel (FE-3) — Steam Workshop search and "add to queue".
 *
 * Query and results are local component state: nothing else consumes them
 * (docs/ui-redesign.md §2.2 "留在组件本地"). Adding a hit goes through
 * `store/queue` so the sidebar badge, dashboard and queue panel see the change
 * immediately.
 *
 * Anchors are canonical testids: `field-search-query`, `action-search`,
 * `list-search-results`, `item-search-<id>`,
 * `status-search-hit-title-<id>` and `action-add-queue-<id>`.
 * The legacy ids/classes are gone.
 */
import { useCallback, useState } from "react";

import { request, toMessage } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorState } from "../components/ErrorState";
import { LoadingState } from "../components/LoadingState";
import { useQueueStore } from "../store/queue";
import { notify } from "../store/ui";

interface SearchHit {
  id: string;
  title: string;
  author: string;
  description: string;
  preview_url: string;
  rating: string;
  subscribers: string;
  installed: boolean;
}

type SearchStatus = "idle" | "searching" | "done" | "error";

export function SearchPanel() {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchHit[]>([]);
  const [status, setStatus] = useState<SearchStatus>("idle");
  const [error, setError] = useState<string | null>(null);

  const submit = useCallback(async () => {
    const text = query.trim();
    if (!text) return;

    setStatus("searching");
    setError(null);
    try {
      const data = await request<{ results?: SearchHit[] }>("get", "/api/search", {
        query: { q: text },
      });
      setResults(data.results ?? []);
      setStatus("done");
    } catch (searchError) {
      setError(toMessage(searchError));
      setResults([]);
      setStatus("error");
      notify.error(`搜索失败: ${toMessage(searchError)}`);
    }
  }, [query]);

  const addToQueue = async (id: string) => {
    try {
      await useQueueStore.getState().add([id]);
      notify.success(`已加入队列: ${id}`);
    } catch (addError) {
      notify.error(`加入失败: ${toMessage(addError)}`);
    }
  };

  return (
    <>
      <header className="panel__head">
        <h2 className="panel__title">
          搜索 Workshop
          <span className="panel__subtitle">输入关键词查找 RimWorld Mod</span>
        </h2>
      </header>

      <div className="toolbar">
        <input
          type="text"
          className="input pa-search-input"
          data-testid="field-search-query"
          placeholder="搜索 RimWorld Mod..."
          aria-label="搜索关键词"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") void submit();
          }}
        />
        <button
          type="button"
          className="btn btn-primary"
          data-testid="action-search"
          disabled={status === "searching"}
          onClick={() => void submit()}
        >
          {status === "searching" ? "搜索中..." : "搜索"}
        </button>
      </div>

      <div className="list pa-panel-fill" data-testid="list-search-results">
        {status === "searching" ? (
          <LoadingState message="搜索中..." testid="status-search-loading" />
        ) : status === "error" ? (
          <ErrorState message={`搜索失败: ${error ?? ""}`} testid="status-search-error" />
        ) : status === "idle" ? (
          <EmptyState icon="🔍" title="输入关键词搜索" testid="status-search-idle" />
        ) : results.length === 0 ? (
          <EmptyState icon="🔍" title="无结果" testid="status-search-empty" />
        ) : (
          results.map((hit) => (
            <div className="list-row pa-search-hit" key={hit.id} data-testid={`item-search-${hit.id}`}>
              <div className="pa-search-hit__main">
                <div className="pa-search-hit__titleline">
                  <span
                    className="pa-search-hit__title"
                    data-testid={`status-search-hit-title-${hit.id}`}
                  >
                    {hit.title}
                  </span>
                  {hit.installed ? <span className="badge badge--success">✓ 已安装</span> : null}
                  <span className="pa-search-hit__author muted">by {hit.author}</span>
                </div>
                {hit.description ? (
                  <div className="pa-search-hit__desc muted">{hit.description}</div>
                ) : null}
              </div>
              <div className="pa-search-hit__meta">
                {hit.rating ? <span>⭐ {hit.rating}</span> : null}
                {hit.subscribers ? <span>{hit.subscribers} 订阅</span> : null}
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  data-testid={`action-add-queue-${hit.id}`}
                  onClick={() => void addToQueue(hit.id)}
                >
                  + 加入队列
                </button>
              </div>
            </div>
          ))
        )}
      </div>
    </>
  );
}

export default SearchPanel;
