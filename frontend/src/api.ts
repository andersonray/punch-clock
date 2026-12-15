// Typed wrappers around the punch_clock/* WebSocket commands (see docs/websocket-api.md).

import type {
  Block,
  BlockInput,
  BlockUpdate,
  Config,
  ExplainNode,
  Group,
  History,
  HistoryEntry,
  HomeAssistant,
  Info,
  NotifyPhone,
  NotifyTestResult,
  Settings,
  Status,
  Tab,
} from "./types";

export type PushEvent =
  | { kind: "config"; config: Config }
  | { kind: "status"; status: Status }
  | { kind: "history"; history: History };

export class PunchClockApi {
  constructor(private readonly hassRef: () => HomeAssistant) {}

  private call<T>(type: string, payload: Record<string, unknown> = {}): Promise<T> {
    return this.hassRef().callWS<T>({ type: `punch_clock/${type}`, ...payload });
  }

  info(): Promise<Info> {
    return this.call("info");
  }

  /** Streams config, status and history snapshots; resubscribes after reconnects. */
  subscribe(callback: (event: PushEvent) => void): Promise<() => Promise<void>> {
    return this.hassRef().connection.subscribeMessage<PushEvent>(callback, {
      type: "punch_clock/subscribe",
    });
  }

  updateSettings(changes: Partial<Settings>): Promise<{ settings: Settings }> {
    return this.call("settings/update", { changes });
  }

  createTab(tab: Partial<Omit<Tab, "id">> & { name: string }): Promise<{ tab: Tab }> {
    return this.call("tabs/create", { tab });
  }

  updateTab(tabId: string, changes: Partial<Omit<Tab, "id">>): Promise<{ tab: Tab }> {
    return this.call("tabs/update", { tab_id: tabId, changes });
  }

  deleteTab(tabId: string): Promise<void> {
    return this.call("tabs/delete", { tab_id: tabId });
  }

  /** Copy a tab and its blocks into a new tab, turned off, right after it. */
  duplicateTab(tabId: string): Promise<{ tab: Tab; blocks: Block[] }> {
    return this.call("tabs/duplicate", { tab_id: tabId });
  }

  reorderTabs(order: string[]): Promise<void> {
    return this.call("tabs/reorder", { order });
  }

  createBlocks(blocks: BlockInput[]): Promise<{ blocks: Block[] }> {
    return this.call("blocks/create", { blocks });
  }

  updateBlock(blockId: string, changes: Partial<BlockInput>): Promise<{ block: Block }> {
    return this.call("blocks/update", { block_id: blockId, changes });
  }

  /** Updates several blocks at once (all or nothing), such as every block of a group. */
  updateBlocks(updates: BlockUpdate[]): Promise<{ blocks: Block[] }> {
    return this.call("blocks/update_many", { updates });
  }

  deleteBlock(blockId: string): Promise<void> {
    return this.call("blocks/delete", { block_id: blockId });
  }

  deleteBlocks(blockIds: string[]): Promise<void> {
    return this.call("blocks/delete_many", { block_ids: blockIds });
  }

  evaluate(conditions: Group): Promise<ExplainNode> {
    return this.call("conditions/evaluate", { conditions });
  }

  reapply(): Promise<void> {
    return this.call("reapply");
  }

  history(): Promise<History> {
    return this.call("history/get");
  }

  /** Undo the latest change, or every change back to and including `entryId`. */
  undo(entryId?: string): Promise<{ undone: HistoryEntry[] }> {
    return this.call("history/undo", entryId ? { entry_id: entryId } : {});
  }

  /** Redo the latest undone change, or every one up to and including `entryId`. */
  redo(entryId?: string): Promise<{ redone: HistoryEntry[] }> {
    return this.call("history/redo", entryId ? { entry_id: entryId } : {});
  }

  /** The phones with the Home Assistant app that failure notifications can go to. */
  notifyPhones(): Promise<{ phones: NotifyPhone[] }> {
    return this.call("notify/phones");
  }

  /** Sends a sample notification with the saved phone and priority settings. */
  notifyTest(): Promise<NotifyTestResult> {
    return this.call("notify/test");
  }
}

/** Best-effort readable message from a failed WebSocket call. */
export function errorMessage(err: unknown): string {
  if (err && typeof err === "object" && "message" in err && typeof err.message === "string") {
    return err.message;
  }
  return String(err);
}
