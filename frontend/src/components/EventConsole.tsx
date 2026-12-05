/**
 * Bottom event console — collapsed 36px bar by default, expandable to the
 * last 240px of chronological events. Contract: docs/design-system.md §4.
 *
 * Rows come from `store/events.ts`; everything that used to be a lone toast
 * now also lands here, so a burst of failed downloads no longer stacks a wall
 * of floating boxes over the panel.
 */
import { useEffect } from "react";

import type { AppEvent, EventCategory } from "../api/types";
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

function EventRow({ event }: { event: AppEvent }) {
  const label = CATEGORY_LABELS[event.category] ?? "系统";
  return (
    <div
      className="console__item"
      data-level={event.level}
      data-category={event.category}
      data-testid={`console-item-${event.id}`}
      title={event.detail || event.message}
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
