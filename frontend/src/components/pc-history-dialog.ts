import { LitElement, css, html } from "lit";
import type { History, HistoryEntry } from "../types";
import { controls } from "../styles";
import { icon, mdiRedo, mdiUndo } from "../icons";
import "./pc-dialog";

/** What an Undo or Redo button in the list asks for: that change and the ones in between. */
export interface HistoryStep {
  entryId: string;
  /** How many changes that is: undoing a change also undoes the changes made after it. */
  count: number;
}

/**
 * The recent changes to the schedule, newest first. Undone changes, which can be redone,
 * are listed above the rest, dimmed. Fires `undo` or `redo` (a HistoryStep) and `closed`.
 */
export class PcHistoryDialog extends LitElement {
  static override properties = {
    open: { type: Boolean },
    history: { attribute: false },
    language: {},
    use24h: { type: Boolean },
  };

  declare open: boolean;
  declare history: History | null;
  declare language: string;
  declare use24h: boolean;

  constructor() {
    super();
    this.open = false;
    this.history = null;
    this.language = "en";
    this.use24h = true;
  }

  private fire(name: string, detail?: HistoryStep): void {
    this.dispatchEvent(new CustomEvent(name, { detail }));
  }

  /** The time of day for today's changes, with the date for older ones. */
  private when(time: string): string {
    const date = new Date(time);
    const today = date.toDateString() === new Date().toDateString();
    return date.toLocaleString(this.language, {
      ...(today ? {} : { month: "short", day: "numeric" }),
      hour: "numeric",
      minute: "2-digit",
      hour12: !this.use24h,
    });
  }

  private renderRow(entry: HistoryEntry, kind: "undo" | "redo", count: number) {
    const others = count - 1;
    const title =
      kind === "undo"
        ? others
          ? `Undo this change and the ${others} made after it`
          : "Undo this change"
        : others
          ? `Redo this change and the ${others} undone before it`
          : "Redo this change";
    return html`<li class=${kind === "redo" ? "undone" : ""}>
      <div class="change">
        <span class="label">${entry.label}</span>
        <span class="muted meta"
          >${this.when(entry.time)}${entry.user ? ` · ${entry.user}` : ""}${
            kind === "redo" ? " · undone" : ""
          }</span
        >
      </div>
      <button
        class="btn text"
        title=${title}
        @click=${() => this.fire(kind, { entryId: entry.id, count })}
      >
        ${icon(kind === "undo" ? mdiUndo : mdiRedo, 18)}${kind === "undo" ? "Undo" : "Redo"}
      </button>
    </li>`;
  }

  protected override render() {
    const undo = this.history?.undo ?? [];
    const redo = this.history?.redo ?? [];
    // Newest first: the last change to redo was made after the next one.
    const undone = redo.map((entry, i) => this.renderRow(entry, "redo", i + 1)).reverse();
    const done = undo.map((entry, i) => this.renderRow(entry, "undo", i + 1));
    return html`<pc-dialog
      .open=${this.open}
      heading="History"
      @closed=${() => this.fire("closed")}
    >
      ${
        undo.length || redo.length
          ? html`<p class="muted hint">
                Recent changes, newest first. Undoing a change also undoes the changes made after
                it.
              </p>
              <ul>
                ${undone}${done}
              </ul>`
          : html`<p class="muted">No changes yet. Changes to the schedule show up here.</p>`
      }
      <p class="muted hint">
        Turning Punch Clock's switches on or off from Home Assistant, such as in an automation,
        isn't listed or undone.
      </p>
      <button slot="actions" class="btn primary" @click=${() => this.fire("closed")}>Done</button>
    </pc-dialog>`;
  }

  static override styles = [
    controls,
    css`
      ul {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      li {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 8px 0;
        border-bottom: 1px solid var(--pc-divider);
      }
      li:last-child {
        border-bottom: none;
      }
      li.undone .label {
        color: var(--pc-text-2);
        text-decoration: line-through;
      }
      .change {
        flex: 1;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 2px;
      }
      .label {
        overflow-wrap: anywhere;
      }
      .meta,
      .hint {
        font-size: 0.8em;
      }
      p {
        margin: 0 0 8px;
      }
      p.hint:last-of-type {
        margin: 12px 0 0;
      }
      .btn svg {
        margin-right: 4px;
      }
    `,
  ];
}
