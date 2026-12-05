"use client";

// Adapted from the RecordsTable component you provided: same visual system (explicit grid lines, restrained tag
// palette, sticky first column, selection with a mixed state, sortable headers, a calculation footer), made
// data-driven so the Library can show its documents with it. Styles: records-table.css.

import { useMemo, useState } from "react";
import "./records-table.css";

export function Icon({ children, size = 14, strokeWidth = 1.8 }: { children: React.ReactNode; size?: number; strokeWidth?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={strokeWidth}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {children}
    </svg>
  );
}

export function Checkbox({ checked, mixed = false, onChange, label }: {
  checked: boolean; mixed?: boolean; onChange: () => void; label: string;
}) {
  return (
    <label className="records-checkbox" title={label} onClick={(e) => e.stopPropagation()}>
      <input type="checkbox" checked={checked} onChange={onChange} aria-label={label} aria-checked={mixed ? "mixed" : checked} />
      <span className={`records-checkbox-box ${checked || mixed ? "is-active" : ""}`}>
        {mixed ? <span className="records-checkbox-dash" /> : checked ? <Icon size={12}><path d="m5 12 4 4L19 6" /></Icon> : null}
      </span>
    </label>
  );
}

export function Tag({ name, color = "#7f858d" }: { name: string; color?: string }) {
  return (
    <span className="records-tag" style={{ "--tag-color": color } as React.CSSProperties}>
      <span className="records-tag-dot" style={{ background: color }} />
      {name}
    </span>
  );
}

export type SortDir = 1 | -1;

export interface RecordsColumn<T> {
  key: string;
  label: string;
  icon?: React.ReactNode;
  width?: number;
  /** makes the header clickable; return a string or number to sort on */
  sortValue?: (row: T) => string | number;
  render: (row: T) => React.ReactNode;
  footer?: React.ReactNode;
  className?: string;
}

export interface RecordsTableProps<T> {
  rows: T[];
  getId: (row: T) => number | string;
  /** the sticky first column (checkbox + mark + name) */
  primary: {
    label: string;
    width?: number;
    sortValue?: (row: T) => string | number;
    mark?: (row: T) => { text: string; color: string };
    name: (row: T) => React.ReactNode;
    onOpen?: (row: T) => void;
    title?: (row: T) => string;
    footer?: React.ReactNode;
  };
  columns: RecordsColumn<T>[];
  selected: Set<number | string>;
  onSelectedChange: (next: Set<number | string>) => void;
  defaultSort?: { key: string; dir: SortDir };
  ariaLabel: string;
  empty?: React.ReactNode;
  maxHeight?: string;
}

function HeaderCell({ label, icon, sortable, active, dir, onSort, className = "" }: {
  label: string; icon?: React.ReactNode; sortable: boolean; active: boolean; dir: SortDir; onSort: () => void; className?: string;
}) {
  return (
    <th className={`records-header-cell ${className}`} aria-sort={active ? (dir === 1 ? "ascending" : "descending") : undefined}>
      <button type="button" className="records-header-button" data-sortable={sortable} onClick={sortable ? onSort : undefined}
        tabIndex={sortable ? 0 : -1}>
        {icon && <span className="records-header-icon">{icon}</span>}
        <span className="truncate">{label}</span>
        {sortable && (
          <span className={`records-sort ${active ? "is-visible" : ""}`} style={{ transform: active && dir === -1 ? "rotate(180deg)" : undefined }}>
            <Icon size={12}><path d="M12 5v14M5 12l7 7 7-7" /></Icon>
          </span>
        )}
      </button>
    </th>
  );
}

export default function RecordsTable<T>({
  rows, getId, primary, columns, selected, onSelectedChange, defaultSort, ariaLabel, empty, maxHeight,
}: RecordsTableProps<T>) {
  const [sort, setSort] = useState<{ key: string; dir: SortDir }>(defaultSort ?? { key: "__primary", dir: 1 });

  const sortFn = useMemo(() => {
    if (sort.key === "__primary") return primary.sortValue;
    return columns.find((c) => c.key === sort.key)?.sortValue;
  }, [sort.key, columns, primary]);

  const visibleRows = useMemo(() => {
    if (!sortFn) return rows;
    return [...rows].sort((a, b) => {
      const x = sortFn(a), y = sortFn(b);
      const v = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
      return v * sort.dir;
    });
  }, [rows, sortFn, sort.dir]);

  const allSelected = visibleRows.length > 0 && visibleRows.every((r) => selected.has(getId(r)));
  const partiallySelected = !allSelected && visibleRows.some((r) => selected.has(getId(r)));

  const toggleSort = (key: string) =>
    setSort((cur) => (cur.key === key ? { key, dir: (cur.dir * -1) as SortDir } : { key, dir: 1 }));
  const toggleRow = (id: number | string) => {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id); else next.add(id);
    onSelectedChange(next);
  };
  const toggleAll = () => {
    const next = new Set(selected);
    if (allSelected) visibleRows.forEach((r) => next.delete(getId(r)));
    else visibleRows.forEach((r) => next.add(getId(r)));
    onSelectedChange(next);
  };

  return (
    <div className="records-shell" style={maxHeight ? ({ "--records-max-height": maxHeight } as React.CSSProperties) : undefined}>
      <div className="records-scroll" tabIndex={0} aria-label={`${ariaLabel}. Scroll to see all columns and rows.`}>
        <table className="records-table">
          <colgroup>
            <col style={{ width: primary.width ?? 360 }} />
            {columns.map((c) => <col key={c.key} style={{ width: c.width }} />)}
          </colgroup>
          <thead>
            <tr>
              <th className="records-header-cell records-sticky-cell" aria-sort={sort.key === "__primary" ? (sort.dir === 1 ? "ascending" : "descending") : undefined}>
                <div className="records-company-header">
                  <Checkbox checked={allSelected} mixed={partiallySelected} onChange={toggleAll} label="Select all" />
                  {primary.sortValue ? (
                    <button type="button" className="records-header-button" data-sortable="true" style={{ padding: 0, height: "auto" }}
                      onClick={() => toggleSort("__primary")}>
                      <span>{primary.label}</span>
                      <span className={`records-sort ${sort.key === "__primary" ? "is-visible" : ""}`}
                        style={{ transform: sort.key === "__primary" && sort.dir === -1 ? "rotate(180deg)" : undefined }}>
                        <Icon size={12}><path d="M12 5v14M5 12l7 7 7-7" /></Icon>
                      </span>
                    </button>
                  ) : <span>{primary.label}</span>}
                </div>
              </th>
              {columns.map((c) => (
                <HeaderCell key={c.key} label={c.label} icon={c.icon} sortable={!!c.sortValue} active={sort.key === c.key}
                  dir={sort.dir} onSort={() => toggleSort(c.key)} className={c.className} />
              ))}
            </tr>
          </thead>
          <tbody>
            {visibleRows.length === 0 && (
              <tr><td colSpan={columns.length + 1} className="records-empty">{empty ?? "Nothing here yet."}</td></tr>
            )}
            {visibleRows.map((row) => {
              const id = getId(row);
              const isSel = selected.has(id);
              const mark = primary.mark?.(row);
              return (
                <tr key={id} className={`records-row ${isSel ? "is-selected" : ""}`}>
                  <td className="records-cell records-sticky-cell">
                    <div className="records-company-cell">
                      <Checkbox checked={isSel} onChange={() => toggleRow(id)} label={`Select ${primary.title?.(row) ?? id}`} />
                      {mark && <span className="records-company-mark" style={{ background: mark.color }}>{mark.text}</span>}
                      <button type="button" className={`records-company-name ${primary.onOpen ? "has-link" : ""}`}
                        onClick={() => primary.onOpen?.(row)} title={primary.title?.(row)}>
                        {primary.name(row)}
                      </button>
                    </div>
                  </td>
                  {columns.map((c) => <td key={c.key} className={`records-cell ${c.className ?? ""}`}>{c.render(row)}</td>)}
                </tr>
              );
            })}
          </tbody>
          {visibleRows.length > 0 && (
            <tfoot>
              <tr className="records-calculation-row">
                <td className="records-cell records-sticky-cell">
                  {primary.footer ?? <><span className="records-calculation-number">{rows.length}</span> count</>}
                </td>
                {columns.map((c) => <td key={c.key} className={`records-cell ${c.className ?? ""}`}>{c.footer ?? <span className="records-muted">—</span>}</td>)}
              </tr>
            </tfoot>
          )}
        </table>
      </div>
    </div>
  );
}
