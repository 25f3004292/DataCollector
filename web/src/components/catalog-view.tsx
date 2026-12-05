import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  BookMarked, BookOpen, Check, CheckCircle2, ChevronDown, Circle, ExternalLink, FileText, FolderOpen, GraduationCap,
  Layers, LibraryBig, LoaderIcon, NotebookPen, Pencil, Plus, Search, Sparkles, StickyNote, Trash2, X,
} from "lucide-react"
import RecordsTable, { Icon, Tag, type RecordsColumn } from "@/components/ui/records-table"
import {
  api, type CatalogItem, type CatalogListing, type CatalogQuery, type ReadingStatus, type Shelf,
} from "@/lib/api"
import { cn } from "@/lib/utils"

// The catalogue: shelves (automatic topic shelves + your own), reading status and notes for every paper and course.

type View =
  | { t: "all" } | { t: "papers" } | { t: "courses" } | { t: "notes" }
  | { t: "status"; v: Exclude<ReadingStatus, ""> } | { t: "topic"; v: string } | { t: "shelf"; v: number }

const STATUS: Record<Exclude<ReadingStatus, "">, { label: string; color: string; icon: React.ElementType }> = {
  "to-read": { label: "To read", color: "#f09a2f", icon: Circle },
  reading: { label: "Reading", color: "#3f9bff", icon: BookOpen },
  done: { label: "Done", color: "#3dbb72", icon: CheckCircle2 },
}
const TIER_COLOR: Record<string, string> = { fundamental: "#3f78ff", frontier: "#9a5cff", survey: "#25a878", applied: "#7f858d" }

function queryFor(v: View): CatalogQuery {
  switch (v.t) {
    case "papers": return { kind: "papers" }
    case "courses": return { kind: "courses" }
    case "notes": return { notes: true }
    case "status": return { status: v.v }
    case "topic": return { topic: v.v }
    case "shelf": return { shelf: v.v }
    default: return {}
  }
}
const same = (a: View, b: View) => a.t === b.t && ("v" in a ? a.v : null) === ("v" in b ? b.v : null)

export function CatalogView({ onResearch }: { onResearch: (topic: string) => void }) {
  const [view, setView] = useState<View>({ t: "all" })
  const [q, setQ] = useState("")
  const [sort, setSort] = useState("added")
  const [data, setData] = useState<CatalogListing | null>(null)
  const [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState<Set<number | string>>(new Set())
  const [openKey, setOpenKey] = useState<string | null>(null)
  const [note, setNote] = useState("")

  const load = useCallback(async () => {
    try {
      setData(await api.catalog({ ...queryFor(view), q: q.trim(), sort, limit: 500 }))
    } catch (e) {
      setNote((e as Error).message)
    } finally {
      setLoading(false)
    }
  }, [view, q, sort])
  useEffect(() => { const t = setTimeout(load, q ? 220 : 0); return () => clearTimeout(t) }, [load, q])
  useEffect(() => { setSelected(new Set()) }, [view])
  useEffect(() => { if (!note) return; const t = setTimeout(() => setNote(""), 3500); return () => clearTimeout(t) }, [note])

  const items = data?.items ?? []
  const shelves = data?.shelves ?? []
  const selItems = items.filter((i) => selected.has(i.key))

  const patchLocal = (key: string, patch: Partial<CatalogItem>) =>
    setData((d) => (d ? { ...d, items: d.items.map((i) => (i.key === key ? { ...i, ...patch } : i)) } : d))

  const setStatus = async (keys: string[], status: ReadingStatus) => {
    await Promise.all(keys.map((k) => api.setCatalog(k, { status })))
    keys.forEach((k) => patchLocal(k, { status }))
    setNote(`${keys.length} item${keys.length === 1 ? "" : "s"} marked ${status ? STATUS[status].label : "no status"}`)
    load()
  }
  const addToShelf = async (shelf: Shelf, keys: string[], add = true) => {
    const r = await api.shelve(shelf.id, keys, add)
    setNote(add ? `Added ${r.changed} to "${shelf.name}"` : `Removed ${r.changed} from "${shelf.name}"`)
    if (!add) setSelected(new Set())
    load()
  }

  const title = (() => {
    switch (view.t) {
      case "all": return "Everything"
      case "papers": return "Papers"
      case "courses": return "Courses"
      case "notes": return "With notes"
      case "status": return STATUS[view.v].label
      case "topic": return data?.topics.find((t) => t.slug === view.v)?.name ?? view.v
      case "shelf": return shelves.find((s) => s.id === view.v)?.name ?? "Shelf"
    }
  })()
  const currentShelf = view.t === "shelf" ? shelves.find((s) => s.id === view.v) : undefined

  const columns: RecordsColumn<CatalogItem>[] = [
    {
      key: "status", label: "Status", width: 132, sortValue: (i) => ["", "to-read", "reading", "done"].indexOf(i.status),
      icon: <Icon size={15}><path d="M20 6 9 17l-5-5" /></Icon>,
      render: (i) => <StatusSelect value={i.status} onChange={(s) => setStatus([i.key], s)} />,
    },
    {
      key: "kind", label: "Kind", width: 190,
      icon: <Icon size={15}><path d="m20.6 13.4-8.6 8.6-8-8V4h10l6.6 6.6a2 2 0 0 1 0 2.8zM7 7h.01" /></Icon>,
      render: (i) => (
        <div className="records-tags">
          {i.kind === "course" ? <Tag name="Course" color="#25a878" /> : <Tag name={i.tier || "paper"} color={TIER_COLOR[i.tier] ?? "#7f858d"} />}
          {i.source && <Tag name={i.source} color="#6c6f75" />}
        </div>
      ),
    },
    {
      key: "topic", label: "Topic", width: 170, sortValue: (i) => i.topic,
      icon: <Icon size={15}><path d="M4 4h6l2 2h8v12H4z" /></Icon>,
      render: (i) => <span className="truncate inline-block max-w-[160px]">{i.topic ? i.topic.replace(/-/g, " ") : <span className="records-muted">—</span>}</span>,
    },
    {
      key: "year", label: "Year", width: 70, sortValue: (i) => i.year || "0", className: "records-num",
      icon: <Icon size={15}><path d="M3 5h18M3 12h12M3 19h7" /></Icon>,
      render: (i) => i.year || <span className="records-muted">—</span>,
    },
    {
      key: "files", label: "Files", width: 90, sortValue: (i) => i.files.length,
      icon: <Icon size={15}><path d="M14 3H6v18h12V7z M14 3v4h4" /></Icon>,
      render: (i) => i.files.length
        ? <span className="flex items-center gap-1.5"><FileText className="w-3.5 h-3.5 text-[var(--ink-3)]" />{i.files.length}</span>
        : <span className="records-muted">—</span>,
      footer: <span>{items.reduce((a, i) => a + i.files.length, 0)} files</span>,
    },
    {
      key: "notes", label: "Notes", width: 260, sortValue: (i) => (i.notes ? 1 : 0),
      icon: <Icon size={15}><path d="M4 20h4L19 9l-4-4L4 16zM14 6l4 4" /></Icon>,
      render: (i) => i.notes
        ? <span className="truncate inline-block max-w-[250px] text-[var(--ink-2)]" title={i.notes}>{i.notes.split("\n")[0]}</span>
        : <span className="records-muted">—</span>,
    },
  ]

  return (
    <div className="grid grid-cols-1 lg:grid-cols-[230px_1fr] gap-5">
      <ShelfPanel data={data} view={view} setView={setView} onChanged={load} onNote={setNote} />

      <div className="min-w-0 space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-[15px] font-medium text-foreground mr-1 flex items-center gap-2">
            {title} <span className="text-muted-foreground font-normal tabular-nums text-[13px]">{data?.total ?? "-"}</span>
          </h2>
          <label className="flex items-center gap-2 h-9 flex-1 min-w-[200px] max-w-sm bg-white/5 rounded-md px-3 text-muted-foreground focus-within:ring-1 focus-within:ring-ring">
            <Search className="w-4 h-4" strokeWidth={1.5} />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search titles, authors, abstracts, your notes..."
              className="flex-1 bg-transparent outline-none text-[13px] text-foreground placeholder:text-muted-foreground/50" aria-label="Search the catalogue" />
            {q && <button onClick={() => setQ("")} aria-label="Clear search"><X className="w-3.5 h-3.5" /></button>}
          </label>
          <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort"
            className="h-9 rounded-md bg-white/5 px-2.5 text-[13px] text-foreground outline-none focus:ring-1 focus:ring-ring">
            <option value="added" className="bg-[#111113]">Recently added</option>
            <option value="title" className="bg-[#111113]">Title A-Z</option>
            <option value="year" className="bg-[#111113]">Newest year</option>
            <option value="score" className="bg-[#111113]">Highest score</option>
          </select>
          {view.t === "topic" && (
            <button onClick={() => onResearch(view.v.replace(/-/g, " "))}
              className="h-9 px-3 rounded-md text-[12.5px] bg-white/5 hover:bg-white/10 text-muted-foreground hover:text-foreground flex items-center gap-1.5">
              <Sparkles className="w-3.5 h-3.5" /> Research more on this
            </button>
          )}
        </div>

        {selItems.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-violet-400/20 bg-violet-500/[0.06] px-3 py-2 animate-in fade-in zoom-in-95 duration-150">
            <span className="text-[13px]"><b className="font-semibold tabular-nums">{selItems.length}</b> selected</span>
            <Menu label="Add to shelf" icon={BookMarked}>
              {(close) => (
                <>
                  {shelves.length === 0 && <div className="px-3 py-2 text-[12.5px] text-muted-foreground">No shelves yet: create one on the left.</div>}
                  {shelves.map((s) => (
                    <button key={s.id} onClick={() => { addToShelf(s, selItems.map((i) => i.key)); close() }}
                      className="w-full text-left px-3 py-1.5 text-[13px] rounded hover:bg-white/[0.06] flex items-center justify-between gap-3">
                      {s.name}<span className="text-muted-foreground tabular-nums text-[11.5px]">{s.count}</span>
                    </button>
                  ))}
                </>
              )}
            </Menu>
            <Menu label="Set status" icon={Check}>
              {(close) => (
                <>
                  {(Object.keys(STATUS) as Exclude<ReadingStatus, "">[]).map((s) => {
                    const S = STATUS[s]
                    return (
                      <button key={s} onClick={() => { setStatus(selItems.map((i) => i.key), s); close() }}
                        className="w-full text-left px-3 py-1.5 text-[13px] rounded hover:bg-white/[0.06] flex items-center gap-2">
                        <S.icon className="w-3.5 h-3.5" style={{ color: S.color }} /> {S.label}
                      </button>
                    )
                  })}
                  <button onClick={() => { setStatus(selItems.map((i) => i.key), ""); close() }}
                    className="w-full text-left px-3 py-1.5 text-[13px] rounded hover:bg-white/[0.06] text-muted-foreground">Clear status</button>
                </>
              )}
            </Menu>
            {currentShelf && (
              <button onClick={() => addToShelf(currentShelf, selItems.map((i) => i.key), false)}
                className="h-8 px-3 rounded-md text-[12.5px] bg-white/5 hover:bg-white/10 flex items-center gap-1.5">
                <X className="w-3.5 h-3.5" /> Remove from "{currentShelf.name}"
              </button>
            )}
            <button onClick={() => setSelected(new Set())} className="ml-auto h-8 px-2 rounded-md text-muted-foreground hover:text-foreground" aria-label="Clear selection">
              <X className="w-4 h-4" />
            </button>
          </div>
        )}
        {note && <p className="text-[12.5px] text-muted-foreground">{note}</p>}

        {loading && !data ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground py-10 justify-center"><LoaderIcon className="w-4 h-4 animate-spin" /> Loading the catalogue...</div>
        ) : (
          <RecordsTable<CatalogItem>
            rows={items}
            getId={(i) => i.key}
            ariaLabel="Catalogue"
            selected={selected}
            onSelectedChange={setSelected}
            maxHeight="calc(100vh - 300px)"
            empty={view.t === "shelf" ? "This shelf is empty. Select items in any view and use “Add to shelf”." :
              q ? "Nothing matches." : "Nothing here yet. Research a topic and everything found shows up in the catalogue."}
            primary={{
              label: "Title", width: 360, sortValue: (i) => i.title.toLowerCase(),
              mark: (i) => i.kind === "course" ? { text: "CRS", color: "#25a878" }
                : i.files.length ? { text: "PDF", color: "#e3474c" } : { text: "REF", color: "#6c6f75" },
              name: (i) => <span className={cn(i.status === "done" && "text-[var(--ink-2)]")}>{i.title}</span>,
              title: (i) => i.title,
              onOpen: (i) => setOpenKey(i.key),
              footer: <><span className="records-calculation-number">{items.length}</span> items</>,
            }}
            columns={columns}
          />
        )}
      </div>

      {openKey && (
        <DetailDrawer itemKey={openKey} shelves={shelves} onClose={() => { setOpenKey(null); load() }}
          onChanged={(patch) => { patchLocal(openKey, patch); }} onShelvesChanged={load} />
      )}
    </div>
  )
}

/* ------------------------------------------------------------------ shelf panel */

function ShelfPanel({ data, view, setView, onChanged, onNote }: {
  data: CatalogListing | null; view: View; setView: (v: View) => void; onChanged: () => void; onNote: (s: string) => void
}) {
  const [adding, setAdding] = useState(false)
  const [name, setName] = useState("")
  const [editing, setEditing] = useState<number | null>(null)
  const [confirm, setConfirm] = useState<number | null>(null)
  const c = data?.counts

  const create = async () => {
    const n = name.trim()
    if (!n) { setAdding(false); return }
    try {
      const s = await api.createShelf(n)
      setName(""); setAdding(false); onChanged(); setView({ t: "shelf", v: s.id })
    } catch (e) { onNote((e as Error).message) }
  }
  const rename = async (s: Shelf, n: string) => {
    setEditing(null)
    if (!n.trim() || n.trim() === s.name) return
    try { await api.renameShelf(s.id, n.trim()); onChanged() } catch (e) { onNote((e as Error).message) }
  }
  const del = async (s: Shelf) => {
    await api.deleteShelf(s.id); setConfirm(null)
    if (view.t === "shelf" && view.v === s.id) setView({ t: "all" })
    onNote(`Deleted shelf "${s.name}" (the items stay in your library)`); onChanged()
  }

  const Row = ({ v, icon: I, label, count, color }: { v: View; icon: React.ElementType; label: string; count?: number; color?: string }) => (
    <button onClick={() => setView(v)}
      className={cn("w-full flex items-center gap-2.5 px-2.5 py-[6px] rounded-md text-[13px] transition-colors text-left",
        same(v, view) ? "bg-white/10 text-foreground" : "text-muted-foreground hover:bg-white/5 hover:text-foreground/90")}>
      <I className="w-[15px] h-[15px] shrink-0" strokeWidth={1.5} style={color ? { color } : undefined} />
      <span className="truncate flex-1">{label}</span>
      {count !== undefined && <span className="text-[11px] tabular-nums text-muted-foreground/70">{count}</span>}
    </button>
  )
  const Heading = ({ children, action }: { children: React.ReactNode; action?: React.ReactNode }) => (
    <div className="flex items-center justify-between px-2.5 mt-4 mb-1">
      <span className="text-[11px] font-semibold tracking-wider text-muted-foreground/50 uppercase">{children}</span>{action}
    </div>
  )

  return (
    <aside className="lg:sticky lg:top-0 self-start rounded-xl border border-border/50 bg-card/50 p-2 lg:max-h-[calc(100vh-200px)] overflow-y-auto" aria-label="Shelves">
      <Row v={{ t: "all" }} icon={LibraryBig} label="Everything" count={c?.all} />
      <Row v={{ t: "papers" }} icon={FileText} label="Papers" count={c?.papers} />
      <Row v={{ t: "courses" }} icon={GraduationCap} label="Courses" count={c?.courses} />
      <Row v={{ t: "notes" }} icon={StickyNote} label="With notes" count={c?.notes} />

      <Heading>Reading</Heading>
      {(Object.keys(STATUS) as Exclude<ReadingStatus, "">[]).map((s) => (
        <Row key={s} v={{ t: "status", v: s }} icon={STATUS[s].icon} label={STATUS[s].label} count={c?.[s]} color={STATUS[s].color} />
      ))}

      <Heading action={
        <button onClick={() => setAdding(true)} className="p-0.5 rounded text-muted-foreground hover:text-foreground hover:bg-white/10" aria-label="New shelf" title="New shelf">
          <Plus className="w-3.5 h-3.5" />
        </button>
      }>My shelves</Heading>
      {adding && (
        <div className="px-1.5 py-1">
          <input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="Shelf name, e.g. Thesis"
            onKeyDown={(e) => { if (e.key === "Enter") create(); if (e.key === "Escape") { setAdding(false); setName("") } }}
            onBlur={create} maxLength={60}
            className="w-full h-8 rounded-md bg-black/40 border border-violet-400/40 px-2 text-[13px] outline-none" aria-label="New shelf name" />
        </div>
      )}
      {(data?.shelves ?? []).length === 0 && !adding && (
        <button onClick={() => setAdding(true)} className="w-full text-left px-2.5 py-1.5 text-[12.5px] text-muted-foreground/70 hover:text-foreground">
          + Create a shelf (e.g. "Thesis", "Read this week")
        </button>
      )}
      {(data?.shelves ?? []).map((s) => editing === s.id ? (
        <div key={s.id} className="px-1.5 py-1">
          <input autoFocus defaultValue={s.name} maxLength={60}
            onKeyDown={(e) => { if (e.key === "Enter") rename(s, (e.target as HTMLInputElement).value); if (e.key === "Escape") setEditing(null) }}
            onBlur={(e) => rename(s, e.target.value)}
            className="w-full h-8 rounded-md bg-black/40 border border-violet-400/40 px-2 text-[13px] outline-none" aria-label="Shelf name" />
        </div>
      ) : (
        <div key={s.id} className="group relative">
          <Row v={{ t: "shelf", v: s.id }} icon={BookMarked} label={s.name} count={s.count} />
          <div className="absolute right-1 top-1/2 -translate-y-1/2 hidden group-hover:flex items-center bg-[#151517] rounded">
            {confirm === s.id ? (
              <button onClick={() => del(s)} className="px-1.5 h-6 rounded text-[11px] text-red-300 bg-red-500/10">Delete?</button>
            ) : (
              <>
                <button onClick={() => setEditing(s.id)} className="p-1 text-muted-foreground hover:text-foreground" aria-label={`Rename ${s.name}`}><Pencil className="w-3 h-3" /></button>
                <button onClick={() => setConfirm(s.id)} className="p-1 text-muted-foreground hover:text-red-300" aria-label={`Delete ${s.name}`}><Trash2 className="w-3 h-3" /></button>
              </>
            )}
          </div>
        </div>
      ))}

      {(data?.topics ?? []).length > 0 && <Heading>Topics</Heading>}
      {(data?.topics ?? []).map((t) => (
        <Row key={t.slug} v={{ t: "topic", v: t.slug }} icon={Layers} label={t.name} count={t.count} />
      ))}
    </aside>
  )
}

/* ------------------------------------------------------------------ bits */

function StatusSelect({ value, onChange }: { value: ReadingStatus; onChange: (s: ReadingStatus) => void }) {
  const S = value ? STATUS[value] : null
  return (
    <span className="relative inline-flex items-center" onClick={(e) => e.stopPropagation()}>
      <span className="inline-flex items-center gap-1.5 text-[12.5px]" style={{ color: S?.color }}>
        {S ? <S.icon className="w-3.5 h-3.5" /> : <Circle className="w-3.5 h-3.5 text-[var(--ink-3)] opacity-50" />}
        <span className={cn(!S && "records-muted")}>{S?.label ?? "Set"}</span>
        <ChevronDown className="w-3 h-3 opacity-50" />
      </span>
      <select value={value} onChange={(e) => onChange(e.target.value as ReadingStatus)} aria-label="Reading status"
        className="absolute inset-0 opacity-0 cursor-pointer">
        <option value="">No status</option>
        <option value="to-read">To read</option>
        <option value="reading">Reading</option>
        <option value="done">Done</option>
      </select>
    </span>
  )
}

function Menu({ label, icon: I, children }: { label: string; icon: React.ElementType; children: (close: () => void) => React.ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <span className="relative">
      <button onClick={() => setOpen((o) => !o)} aria-expanded={open}
        className="h-8 px-3 rounded-md text-[12.5px] bg-white/5 hover:bg-white/10 flex items-center gap-1.5">
        <I className="w-3.5 h-3.5" /> {label} <ChevronDown className="w-3 h-3 opacity-60" />
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div className="absolute left-0 top-full mt-1 min-w-[200px] max-h-72 overflow-y-auto z-50 rounded-lg border border-white/10 bg-[#141416] shadow-2xl p-1 animate-in fade-in zoom-in-95 duration-100">
            {children(() => setOpen(false))}
          </div>
        </>
      )}
    </span>
  )
}

/* ------------------------------------------------------------------ detail drawer */

function DetailDrawer({ itemKey, shelves, onClose, onChanged, onShelvesChanged }: {
  itemKey: string; shelves: Shelf[]; onClose: () => void
  onChanged: (patch: Partial<CatalogItem>) => void; onShelvesChanged: () => void
}) {
  const [item, setItem] = useState<CatalogItem | null>(null)
  const [notes, setNotes] = useState("")
  const [saved, setSaved] = useState<"idle" | "saving" | "saved">("idle")
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    setItem(null)
    api.catalogItem(itemKey).then((it) => { setItem(it); setNotes(it.notes) }).catch(() => onClose())
  }, [itemKey]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose()
    window.addEventListener("keydown", esc)
    return () => window.removeEventListener("keydown", esc)
  }, [onClose])

  const saveNotes = (text: string) => {
    setNotes(text)
    setSaved("saving")
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(async () => {
      await api.setCatalog(itemKey, { notes: text })
      onChanged({ notes: text, has_notes: !!text.trim() })
      setSaved("saved")
    }, 600)
  }
  const setStatus = async (s: ReadingStatus) => {
    await api.setCatalog(itemKey, { status: s })
    setItem((it) => (it ? { ...it, status: s } : it))
    onChanged({ status: s })
  }
  const toggleShelf = async (s: Shelf) => {
    if (!item) return
    const on = item.shelves.includes(s.id)
    await api.shelve(s.id, [itemKey], !on)
    setItem({ ...item, shelves: on ? item.shelves.filter((x) => x !== s.id) : [...item.shelves, s.id] })
    onShelvesChanged()
  }

  const sizeOf = (n: number) => (n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`)
  const grouped = useMemo(() => {
    const g = new Map<string, NonNullable<CatalogItem["files"]>>()
    for (const f of item?.files ?? []) g.set(f.section || "", [...(g.get(f.section || "") ?? []), f])
    return [...g.entries()]
  }, [item])

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-label="Item details">
      <div className="absolute inset-0 bg-black/50 backdrop-blur-[2px]" onClick={onClose} />
      <div className="relative w-full max-w-[460px] h-full bg-[#101012] border-l border-white/[0.07] shadow-2xl overflow-y-auto animate-in slide-in-from-right-8 duration-200">
        {!item ? (
          <div className="p-6 flex items-center gap-2 text-sm text-muted-foreground"><LoaderIcon className="w-4 h-4 animate-spin" /> Loading...</div>
        ) : (
          <div className="p-6 space-y-5">
            <div className="flex items-start gap-3">
              <div className="flex-1 min-w-0">
                <div className="flex flex-wrap gap-1.5 mb-2 records-tags">
                  {item.kind === "course" ? <Tag name="Course" color="#25a878" /> : <Tag name={item.tier || "paper"} color={TIER_COLOR[item.tier] ?? "#7f858d"} />}
                  {item.source && <Tag name={item.source} color="#6c6f75" />}
                  {item.year && <Tag name={item.year} color="#6c6f75" />}
                </div>
                <h3 className="text-[17px] leading-snug font-medium text-foreground">{item.title}</h3>
                {item.authors.length > 0 && <p className="text-[12.5px] text-muted-foreground mt-1">{item.authors.join(", ")}</p>}
              </div>
              <button onClick={onClose} className="p-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-white/5" aria-label="Close"><X className="w-4 h-4" /></button>
            </div>

            <div className="flex flex-wrap gap-2">
              <a href={item.url} target="_blank" rel="noreferrer noopener"
                className="h-8 px-3 rounded-md text-[12.5px] bg-white/5 hover:bg-white/10 flex items-center gap-1.5">
                <ExternalLink className="w-3.5 h-3.5" /> {item.kind === "course" ? "Course page" : "Source page"}
              </a>
              {item.files[0] && (
                <a href={api.fileUrl(item.files[0].id)} target="_blank" rel="noreferrer noopener"
                  className="h-8 px-3 rounded-md text-[12.5px] bg-white text-[#0A0A0B] font-medium flex items-center gap-1.5">
                  <FileText className="w-3.5 h-3.5" /> Open {item.kind === "course" ? "first file" : "PDF"}
                </a>
              )}
            </div>

            <section>
              <div className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground/60 mb-2">Reading status</div>
              <div className="flex rounded-lg bg-white/5 p-1" role="radiogroup" aria-label="Reading status">
                {(Object.keys(STATUS) as Exclude<ReadingStatus, "">[]).map((s) => {
                  const S = STATUS[s]
                  const on = item.status === s
                  return (
                    <button key={s} role="radio" aria-checked={on} onClick={() => setStatus(on ? "" : s)}
                      className={cn("flex-1 h-8 rounded-md text-[12.5px] flex items-center justify-center gap-1.5 transition-colors",
                        on ? "bg-white/10 text-foreground" : "text-muted-foreground hover:text-foreground")}>
                      <S.icon className="w-3.5 h-3.5" style={{ color: on ? S.color : undefined }} /> {S.label}
                    </button>
                  )
                })}
              </div>
            </section>

            <section>
              <div className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground/60 mb-2">Shelves</div>
              {shelves.length === 0 ? (
                <p className="text-[12.5px] text-muted-foreground">Create a shelf in the panel on the left, then add items to it.</p>
              ) : (
                <div className="flex flex-wrap gap-1.5">
                  {shelves.map((s) => {
                    const on = item.shelves.includes(s.id)
                    return (
                      <button key={s.id} onClick={() => toggleShelf(s)} aria-pressed={on}
                        className={cn("h-7 px-2.5 rounded-full text-[12px] border flex items-center gap-1 transition-colors",
                          on ? "border-violet-400/50 bg-violet-500/15 text-violet-100" : "border-white/10 text-muted-foreground hover:text-foreground")}>
                        {on ? <Check className="w-3 h-3" /> : <Plus className="w-3 h-3" />} {s.name}
                      </button>
                    )
                  })}
                </div>
              )}
            </section>

            <section>
              <div className="flex items-center justify-between mb-2">
                <span className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground/60 flex items-center gap-1.5">
                  <NotebookPen className="w-3.5 h-3.5" /> Notes
                </span>
                <span className="text-[11px] text-muted-foreground/60">{saved === "saving" ? "Saving..." : saved === "saved" ? "Saved" : ""}</span>
              </div>
              <textarea value={notes} onChange={(e) => saveNotes(e.target.value)} rows={7}
                placeholder="Your notes: key ideas, questions, how it connects to other papers..."
                className="w-full rounded-lg bg-white/[0.03] border border-white/[0.07] p-3 text-[13.5px] leading-relaxed text-foreground placeholder:text-muted-foreground/40 outline-none focus:border-violet-400/40 resize-y"
                aria-label="Notes" />
            </section>

            {item.files.length > 0 && (
              <section>
                <div className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground/60 mb-2">
                  Files <span className="normal-case tracking-normal font-normal">({item.files.length})</span>
                </div>
                <div className="space-y-3">
                  {grouped.map(([section, fs]) => (
                    <div key={section}>
                      {section && <div className="text-[12px] text-muted-foreground mb-1">{section}</div>}
                      <ul className="space-y-0.5">
                        {fs.map((f) => (
                          <li key={f.id} className="flex items-center gap-2 text-[13px] group">
                            <FileText className="w-3.5 h-3.5 shrink-0 text-muted-foreground" />
                            <a href={api.fileUrl(f.id)} target="_blank" rel="noreferrer noopener" className="truncate flex-1 hover:text-violet-200">{f.name}</a>
                            <span className="text-[11px] text-muted-foreground tabular-nums">{sizeOf(f.size)}</span>
                            <button onClick={() => api.reveal({ file_id: f.id })} className="opacity-0 group-hover:opacity-100 p-0.5 text-muted-foreground hover:text-foreground" aria-label="Show in folder">
                              <FolderOpen className="w-3.5 h-3.5" />
                            </button>
                          </li>
                        ))}
                      </ul>
                    </div>
                  ))}
                </div>
              </section>
            )}

            {item.summary && (
              <section>
                <div className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground/60 mb-2">Abstract</div>
                <p className="text-[13px] leading-relaxed text-white/70 whitespace-pre-line">{item.summary.replace(/<[^>]+>/g, " ")}</p>
              </section>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
