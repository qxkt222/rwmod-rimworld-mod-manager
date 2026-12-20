/**
 * Bottom event console — collapsed 36px bar by default, expandable to the
 * last 240px of chronological events. Contract: docs/design-system.md §4.
 *
 * Rows come from `store/events.ts`; everything that used to be a lone toast
 * now also lands here, so a burst of failed downloads no longer stacks a wall
 * of floating boxes over the panel.
 */
import { useEffect, type KeyboardEvent } from "react";

import type { AppEvent, EventCategory } from "../api/types";
import { useConflictsStore } from "../store/conflicts";
import { useEventsStore } from "../store/events";

const CATEGORY_LABELS: Record<EventCategory, string> = {
  notify: "通知",
  queue: "队列",
  update: "更新",
  download: "下载",
  connection: "连接",
  history: "历史",
  system: "系统",
};

const EMPTY_TEXT = "暂无事件";

function formatTime(ts: string): string {
  // Backend stores UTC "YYYY-MM-DD HH:MM:SS"; accept ISO too.
  const iso = ts.includes("T") ? ts : `${ts.replace(" ", "T")}Z`;
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return ts.slice(11, 19) || "--:--:--";
  return parsed.toLocaleTimeString("zh-CN", {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

/** Structured payload of a conflict lifecycle event (v0.10). */
export interface ConflictEventPayload {
  conflict_id: number;
  workshop_id?: string;
}

/**
 * Conflict events carry `detail = {"conflict_id": <int>, "workshop_id": "<id>"}`
 * (JSON string) with category `download` (created) or `system` (resolved).
 * Returns null for every other event.
 */
export function parseConflictEvent(event: AppEvent): ConflictEventPayload | null {
  if (event.category !== "download" && event.category !== "system") return null;
  const detail = (event.detail ?? "").trim();
  if (!detail.startsWith("{")) return null;
  try {
    const parsed = JSON.parse(detail) as { conflict_id?: unknown; workshop_id?: unknown };
    if (!parsed || typeof parsed !== "object") return null;
    if (typeof parsed.conflict_id !== "number" || !Number.isFinite(parsed.conflict_id)) {
      return null;
    }
    return {
      conflict_id: parsed.conflict_id,
      workshop_id: typeof parsed.workshop_id === "string" ? parsed.workshop_id : undefined,
    };
  } catch {
    return null;
  }
}

function EventRow({ event }: { event: AppEvent }) {
  const label = CATEGORY_LABELS[event.category] ?? "系统";
  const conflict = parseConflictEvent(event);
  const openConflicts = () => {
    void useConflictsStore.getState().openDialog();
  };
  const onKeyDown = (keyEvent: KeyboardEvent<HTMLDivElement>) => {
    if (keyEvent.key === "Enter" || keyEvent.key === " ") {
      keyEvent.preventDefault();
      openConflicts();
    }
  };
  return (
    <div
      className={`console__item${conflict ? " console__item--action" : ""}`}
      data-level={event.level}
      data-category={event.category}
      data-testid={`console-item-${event.id}`}
      data-conflict-id={conflict ? conflict.conflict_id : undefined}
      title={event.detail || event.message}
      role={conflict ? "button" : undefined}
      tabIndex={conflict ? 0 : undefined}
      onClick={conflict ? openConflicts : undefined}
      onKeyDown={conflict ? onKeyDown : undefined}
    >
      <time className="console__time" dateTime={event.ts}>
        {formatTime(event.ts)}
      </time>
      <span className="console__cat">{label}</span>
      <span className="console__msg">{event.message}</span>
    </div>
  );
}

export function EventConsole() {
  const events = useEventsStore((state) => state.events);
  const open = useEventsStore((state) => state.open);
  const unread = useEventsStore((state) => state.unread);
  const toggle = useEventsStore((state) => state.toggle);
  const clear = useEventsStore((state) => state.clear);
  const refresh = useEventsStore((state) => state.refresh);
  const seedHistory = useEventsStore((state) => state.seedHistory);

  useEffect(() => {
    void refresh().then(() => seedHistory());
  }, [refresh, seedHistory]);

  const latest = events[0];

  return (
    <footer
      className="console"
      data-open={open ? "true" : "false"}
      data-testid="console-events"
    >
      <div className="console__bar" onClick={toggle}>
        <button
          type="button"
          className="console__chevron"
          aria-expanded={open}
          aria-controls="event-console-body"
          aria-label={open ? "收起事件控制台" : "展开事件控制台"}
          data-testid="console-toggle"
          onClick={(event) => {
            event.stopPropagation();
            toggle();
          }}
        >
          ›
        </button>

        <span
          className="status-dot"
          data-level={latest?.level ?? "info"}
          aria-hidden="true"
        />

        <span className="console__latest" data-empty={latest ? "false" : "true"}>
          {latest ? latest.message : EMPTY_TEXT}
        </span>

        <span className="console__spacer" />

        <span
          className="console__unread"
          data-zero={unread === 0 ? "true" : "false"}
          data-testid="console-unread"
          aria-label={`${unread} 条未读事件`}
        >
          {unread > 99 ? "99+" : unread}
        </span>

        <span className="console__meta">{events.length} 条</span>

        <button
          type="button"
          className="console__action"
          data-testid="console-clear"
          onClick={(event) => {
            event.stopPropagation();
            void clear();
          }}
        >
          清空
        </button>
      </div>

      <div
        className="console__body"
        id="event-console-body"
        role="log"
        aria-live="polite"
        aria-label="事件流"
      >
        {events.length === 0 ? (
          <div className="console__empty">{EMPTY_TEXT}</div>
        ) : (
          events.map((event) => <EventRow key={event.id} event={event} />)
        )}
      </div>
    </footer>
  );
}

export default EventConsole;
