/**
 * Application shell — Topbar + Sidebar + PanelHost + global overlays.
 * Wired in one place so the overlays and shortcuts mount exactly once.
 */
import { useEffect } from "react";

import { CommandPalette } from "../components/CommandPalette";
import { ConflictDialog } from "../components/ConflictDialog";
import { DialogHost } from "../components/DialogHost";
import { EventConsole } from "../components/EventConsole";
import { ToastViewport } from "../components/ToastViewport";
import { useConflictsStore } from "../store/conflicts";
import { useUIStore } from "../store/ui";
import { useGlobalShortcuts } from "../app/shortcuts";
import { PanelHost } from "./PanelHost";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";

export interface AppShellProps {
  version: string;
  status: string;
}

export function AppShell({ version, status }: AppShellProps) {
  useGlobalShortcuts();
  const theme = useUIStore((state) => state.theme);
  const conflictsOpen = useConflictsStore((state) => state.open);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  useEffect(() => {
    // First snapshot of pending conflicts: the store auto-opens the dialog
    // when any pending conflict exists and never re-opens closed ones unless
    // a new conflict id shows up (v0.10).
    void useConflictsStore.getState().refresh();
  }, []);

  return (
    <>
      <Topbar version={version} status={status} />
      <div className="main">
        <Sidebar />
        <PanelHost />
      </div>
      <EventConsole />
      <ToastViewport />
      <CommandPalette />
      <DialogHost />
      {conflictsOpen ? <ConflictDialog /> : null}
    </>
  );
}

export default AppShell;
