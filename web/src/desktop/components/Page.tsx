// SPDX-License-Identifier: Apache-2.0
/**
 * The v0.1.1 page pattern (v0.1.1 layout): a main list
 * or table and a right inspector for the selected row, under a one-line header
 * the shell draws from what the page publishes.
 *
 * Tables give every column a maximum width, so a wide window adds space after
 * the last column (and to the inspector), never between the columns of a row.
 */
import React, { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { fittingColumns, gridMinWidth } from "../gridColumns.ts";

// -- header ---------------------------------------------------------------------

export interface PageHeaderSpec {
  /** One meta line next to the title, e.g. "4 scenes · 72.6 s · 1.4 GB". */
  meta?: React.ReactNode;
  /** The page's primary action(s), at the top right. */
  actions?: React.ReactNode;
  /** Shown next to the page in the sidebar ("4", "1 running"); only real counts. */
  navCount?: string;
}

/**
 * The published headers live in a small store outside React state. Only the
 * shell's leaf components (header meta, header actions, sidebar counts)
 * subscribe to it, so a page publishing its header never re-renders the page
 * itself. (Keeping the headers in the shell's state did: every publish
 * re-rendered the shell and with it the page, whose effect published again —
 * an endless render loop that also reset controlled inputs mid-edit.)
 */
export interface PageHeaderStore {
  get(page: string): PageHeaderSpec | undefined;
  set(page: string, spec: PageHeaderSpec | null): void;
  subscribe(listener: () => void): () => void;
}

export function createPageHeaderStore(): PageHeaderStore {
  const specs = new Map<string, PageHeaderSpec>();
  const listeners = new Set<() => void>();
  return {
    get: (page) => specs.get(page),
    set: (page, spec) => {
      if (spec === null) {
        if (!specs.delete(page)) return;
      } else {
        specs.set(page, spec);
      }
      for (const listener of [...listeners]) listener();
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}

const PageHeaderContext = createContext<PageHeaderStore | null>(null);

export const PageHeaderProvider = PageHeaderContext.Provider;

/** Publish this page's header meta and actions to the shell while mounted. */
export function usePageHeader(page: string, spec: PageHeaderSpec): void {
  const store = useContext(PageHeaderContext);
  useEffect(() => {
    store?.set(page, spec);
  });
  useEffect(() => () => store?.set(page, null), [page, store]);
}

/** What a page published; for the shell's leaf components only. */
export function usePublishedHeader(page: string): PageHeaderSpec | undefined {
  const store = useContext(PageHeaderContext);
  return useSyncExternalStore(
    store ? store.subscribe : noSubscribe,
    () => store?.get(page),
    () => undefined,
  );
}

const noSubscribe = () => () => undefined;

/** The header's meta line for a page. */
export function PublishedMeta({ page }: { page: string }) {
  const meta = usePublishedHeader(page)?.meta;
  return meta ? <span className="c-header-meta">{meta}</span> : null;
}

/** The header's primary actions for a page. */
export function PublishedActions({ page }: { page: string }) {
  return <>{usePublishedHeader(page)?.actions ?? null}</>;
}

/**
 * A sidebar button whose count ("4", "1 running") comes from what its page
 * published, or from `count` when given. The count is drawn by CSS from
 * `data-count`, so the button's text stays its label.
 */
export function NavCountButton({
  page,
  count,
  liveClassName,
  className,
  children,
  ...rest
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { page: string; count?: string; liveClassName?: string }) {
  const published = usePublishedHeader(page)?.navCount;
  const shown = count ?? published;
  return (
    <button
      {...rest}
      className={`${className ?? ""}${shown && liveClassName ? ` ${liveClassName}` : ""}`}
      data-count={shown || undefined}
    >
      {children}
    </button>
  );
}

// -- layout ---------------------------------------------------------------------

export function PageLayout({
  children,
  inspector,
  inspectorLabel,
}: {
  children: React.ReactNode;
  inspector?: React.ReactNode;
  inspectorLabel?: string;
}) {
  return (
    <div className={`c-page${inspector ? " has-inspector" : ""}`}>
      <div className="c-page-main">{children}</div>
      {inspector ? (
        <aside className="c-inspector" aria-label={inspectorLabel ?? "Details"}>
          {inspector}
        </aside>
      ) : null}
    </div>
  );
}

/** A bar above a table: filters on the left, a count or note on the right. */
export function PageToolbar({ children }: { children: React.ReactNode }) {
  return <div className="c-page-toolbar">{children}</div>;
}

export function InspectorSection({
  title,
  children,
  className,
}: {
  title?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section className={`c-inspector-section${className ? ` ${className}` : ""}`}>
      {title ? <div className="c-inspector-label">{title}</div> : null}
      {children}
    </section>
  );
}

/** Label/value pairs in two columns, like the mock's Duration / Frames grid. */
export function Facts({ items }: { items: Array<[string, React.ReactNode] | null | false | undefined> }) {
  const shown = items.filter((item): item is [string, React.ReactNode] => Boolean(item));
  if (shown.length === 0) return null;
  return (
    <dl className="c-facts">
      {shown.map(([label, value]) => (
        <div key={label} className="c-fact">
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** A short horizontal bar, 0..1. */
export function MiniBar({ value, tone = "neutral", label }: { value: number; tone?: "neutral" | "ok" | "primary" | "warn" | "danger"; label?: string }) {
  const pct = Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0)) * 100;
  return (
    <span className={`c-minibar tone-${tone}`} role={label ? "img" : undefined} aria-label={label}>
      <span style={{ width: `${pct}%` }} />
    </span>
  );
}

// -- table ----------------------------------------------------------------------

export interface GridColumn<T> {
  key: string;
  header: React.ReactNode;
  /** Narrowest and widest the column may be, in px. Equal for a fixed column. */
  min: number;
  max: number;
  align?: "left" | "right";
  /**
   * The column may be left out when the table is too narrow for all of them; the
   * lowest number goes first. Only for what the page also shows elsewhere.
   */
  drop?: number;
  render: (row: T, index: number) => React.ReactNode;
}

export interface GridTableProps<T> {
  label: string;
  columns: GridColumn<T>[];
  rows: T[];
  rowKey: (row: T, index: number) => string;
  selectedKey?: string | null;
  onSelect?: (row: T, index: number) => void;
  /** Enter on the selected row, or a double click. */
  onActivate?: (row: T, index: number) => void;
  rowHeight?: number;
  empty?: React.ReactNode;
  rowClassName?: (row: T) => string | undefined;
}

export function gridTemplate(columns: Array<{ min: number; max: number }>): string {
  return columns.map((column) => (column.min === column.max ? `${column.min}px` : `minmax(${column.min}px, ${column.max}px)`)).join(" ");
}

export function GridTable<T>({
  label,
  columns: allColumns,
  rows,
  rowKey,
  selectedKey,
  onSelect,
  onActivate,
  rowHeight = 36,
  empty,
  rowClassName,
}: GridTableProps<T>) {
  const ref = useRef<HTMLDivElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState<number | null>(null);
  const mayDrop = allColumns.some((column) => column.drop !== undefined);
  useLayoutEffect(() => {
    const node = scroller.current;
    if (!mayDrop || !node) return;
    // 0 is a page that is not shown, not a narrow one: the last width stays.
    const measure = () => {
      if (node.clientWidth > 0) setWidth(node.clientWidth);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [mayDrop]);
  const columns = fittingColumns(allColumns, width);
  const template = gridTemplate(columns);
  const minWidth = gridMinWidth(columns);
  const selectedIndex = rows.findIndex((row, index) => rowKey(row, index) === selectedKey);

  const select = (index: number) => {
    const row = rows[index];
    if (row === undefined) return;
    onSelect?.(row, index);
    ref.current?.querySelector(`[data-row-index="${index}"]`)?.scrollIntoView?.({ block: "nearest" });
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (rows.length === 0) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      select(Math.min(rows.length - 1, selectedIndex + 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      select(Math.max(0, selectedIndex - 1));
    } else if (event.key === "Enter" && selectedIndex >= 0) {
      event.preventDefault();
      onActivate?.(rows[selectedIndex], selectedIndex);
    }
  };

  return (
    <div ref={scroller} className="c-grid-scroll">
      <div
        ref={ref}
        role="grid"
        aria-label={label}
        aria-rowcount={rows.length + 1}
        tabIndex={0}
        onKeyDown={onKeyDown}
        className="c-grid"
        style={{ minWidth }}
      >
        <div role="row" className="c-grid-head" style={{ gridTemplateColumns: template }}>
          {columns.map((column) => (
            <span key={column.key} role="columnheader" className={column.align === "right" ? "is-right" : undefined}>
              {column.header}
            </span>
          ))}
        </div>
        {rows.length === 0 && empty ? <div className="c-grid-empty">{empty}</div> : null}
        {rows.map((row, index) => {
          const key = rowKey(row, index);
          const selected = key === selectedKey;
          return (
            <div
              key={key}
              role="row"
              aria-selected={selected}
              data-row-index={index}
              className={`c-grid-row${selected ? " is-selected" : ""}${rowClassName?.(row) ? ` ${rowClassName(row)}` : ""}`}
              style={{ gridTemplateColumns: template, minHeight: rowHeight }}
              onClick={() => onSelect?.(row, index)}
              onDoubleClick={() => onActivate?.(row, index)}
            >
              {columns.map((column) => (
                <span key={column.key} role="gridcell" className={column.align === "right" ? "is-right" : undefined}>
                  {column.render(row, index)}
                </span>
              ))}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** Select the first row when nothing (or something no longer listed) is selected. */
export function useDefaultSelection<T>(
  rows: T[],
  rowKey: (row: T, index: number) => string,
  selectedKey: string | null,
  setSelectedKey: (key: string | null) => void,
): void {
  useEffect(() => {
    if (rows.length === 0) {
      if (selectedKey !== null) setSelectedKey(null);
      return;
    }
    if (selectedKey === null || !rows.some((row, index) => rowKey(row, index) === selectedKey)) {
      setSelectedKey(rowKey(rows[0], 0));
    }
  }, [rows, rowKey, selectedKey, setSelectedKey]);
}
