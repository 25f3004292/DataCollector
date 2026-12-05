import { useEffect, useMemo, useState } from "react"
import {
  Download, ExternalLink, FileArchive, FolderOpen, GraduationCap, Layers, LoaderIcon, Search, Sparkles, Trash2, X,
} from "lucide-react"
import RecordsTable, { Icon, Tag, type RecordsColumn } from "@/components/ui/records-table"
import { api, type FileRow, type FilesListing } from "@/lib/api"
import { cn } from "@/lib/utils"

const KIND: Record<string, { label: string; color: string }> = {
  paper: { label: "Paper", color: "#3f78ff" },
  "lecture-notes": { label: "Lecture notes", color: "#25a878" },
  slides: { label: "Slides", color: "#f09a2f" },
  assignment: { label: "Assignment", color: "#c84f9d" },
  exam: { label: "Exam", color: "#ee6572" },
  reading: { label: "Reading", color: "#16a6c7" },
  recitation: { label: "Recitation", color: "#92b72d" },
  transcript: { label: "Transcript", color: "#7f858d" },
  syllabus: { label: "Syllabus", color: "#9a5cff" },
  code: { label: "Code", color: "#7f858d" },
  link: { label: "Course page", color: "#9a5cff" },
  "course-material": { label: "Course file", color: "#25a878" },
}
const EXT_MARK: Record<string, string> = { pdf: "#e3474c", url: "#8b5cf6", zip: "#6c6f75", ipynb: "#f09a2f", py: "#3f78ff" }

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`
  if (n < 1024 ** 3) return `${(n / 1024 / 1024).toFixed(1)} MB`
  return `${(n / 1024 ** 3).toFixed(2)} GB`
}
const fmtDate = (t: number) =>
  new Date(t * 1000).toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" })

function chatLabel(folder: string) {
  const [stamp, ...rest] = folder.split(" — ")
  return { title: rest.join(" — ") || folder, stamp: stamp.replace(/^(\d{4}-\d{2}-\d{2}) (\d{2})-(\d{2})$/, "$1 $2:$3") }
}

export function DocumentsView({ initialChatId }: { initialChatId?: number | null }) {
  const [data, setData] = useState<FilesListing | null>(null)
  const [q, setQ] = useState("")
  const [folder, setFolder] = useState<string>("")
  const [category, setCategory] = useState<string>("")
  const [selected, setSelected] = useState<Set<number | string>>(new Set())
  const [loading, setLoading] = useState(true)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [note, setNote] = useState("")

  const load = async () => {
    try {
      setData(await api.files({ q: q.trim(), category }))
    } finally {
      setLoading(false)
    }
  }
  useEffect(() => { const t = setTimeout(load, q ? 220 : 0); return () => clearTimeout(t) }, [q, category]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (initialChatId != null && data) {
      const f = data.folders.find((x) => x.chat_id === initialChatId)
      if (f) setFolder(f.folder)
    }
  }, [initialChatId, data?.folders.length]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!confirmDelete) return; const t = setTimeout(() => setConfirmDelete(false), 4000); return () => clearTimeout(t) }, [confirmDelete])
  useEffect(() => { if (!note) return; const t = setTimeout(() => setNote(""), 3500); return () => clearTimeout(t) }, [note])

  const rows = useMemo(() => (data?.files ?? []).filter((f) => !folder || f.folder === folder), [data, folder])
  const selRows = rows.filter((r) => selected.has(r.id))
  const selBytes = selRows.reduce((a, r) => a + r.size, 0)
  const totalBytes = rows.reduce((a, r) => a + r.size, 0)

  const open = (r: FileRow) => {
    if (r.ext === "url") window.open(r.page_url || r.source_url, "_blank", "noopener")
    else window.open(api.fileUrl(r.id), "_blank", "noopener")
  }
  const selectNewest = () => {
    if (!rows.length) return
    const newest = Math.max(...rows.map((r) => r.added))
    // one research turn = one batch: everything saved within 15 minutes of the newest file
    setSelected(new Set(rows.filter((r) => newest - r.added < 15 * 60).map((r) => r.id)))
  }
  const del = async () => {
    const ids = selRows.map((r) => r.id)
    const r = await api.deleteFiles(ids)
    setSelected(new Set())
    setConfirmDelete(false)
    setNote(`Deleted ${r.deleted} file${r.deleted === 1 ? "" : "s"}`)
    load()
  }
  const reveal = async (t: { file_id?: number; folder?: string }) => {
    try { await api.reveal(t) } catch (e) { setNote((e as Error).message) }
  }

  const columns: RecordsColumn<FileRow>[] = [
    {
      key: "kind", label: "Type", width: 210, sortValue: (r) => r.kind,
      icon: <Icon size={15}><path d="m20.6 13.4-8.6 8.6-8-8V4h10l6.6 6.6a2 2 0 0 1 0 2.8zM7 7h.01" /></Icon>,
      render: (r) => (
        <div className="records-tags">
          <Tag name={(KIND[r.kind] ?? KIND["course-material"]).label} color={(KIND[r.kind] ?? KIND["course-material"]).color} />
          {r.source && <Tag name={r.source} color="#6c6f75" />}
        </div>
      ),
    },
    {
      key: "where", label: "Course / topic", width: 300, sortValue: (r) => `${r.group} ${r.section}`,
      icon: <Icon size={15}><path d="M4 4h6l2 2h8v12H4z" /></Icon>,
      render: (r) => (
        <span className="flex items-center gap-1.5 max-w-[290px]" title={`${r.category} / ${r.group}${r.section ? ` / ${r.section}` : ""}`}>
          {r.category === "Courses" ? <GraduationCap className="w-3.5 h-3.5 shrink-0 text-[var(--ink-3)]" /> : <Layers className="w-3.5 h-3.5 shrink-0 text-[var(--ink-3)]" />}
          <span className="truncate">{r.group}{r.section ? <span className="records-muted"> / {r.section}</span> : null}</span>
        </span>
      ),
    },
    {
      key: "chat", label: "Chat", width: 230, sortValue: (r) => r.folder,
      icon: <Icon size={15}><path d="M21 12a8 8 0 0 1-11.5 7.2L4 20l1-4.6A8 8 0 1 1 21 12z" /></Icon>,
      render: (r) => { const c = chatLabel(r.folder); return <span className="truncate inline-block max-w-[220px]" title={r.folder}>{c.title}</span> },
    },
    {
      key: "added", label: "Added", width: 170, sortValue: (r) => r.added,
      icon: <Icon size={15}><path d="M3 5h18M3 12h12M3 19h7M18 15v6m-3-3h6" /></Icon>,
      render: (r) => fmtDate(r.added),
      footer: rows.length ? <span>latest {fmtDate(Math.max(...rows.map((r) => r.added)))}</span> : undefined,
    },
    {
      key: "size", label: "Size", width: 100, sortValue: (r) => r.size, className: "records-num",
      icon: <Icon size={15}><path d="M4 6h16M4 12h10M4 18h6" /></Icon>,
      render: (r) => formatBytes(r.size),
      footer: <span><span className="records-calculation-number">{formatBytes(totalBytes)}</span> total</span>,
    },
    {
      key: "links", label: "Links", width: 190,
      icon: <Icon size={15}><path d="M10 13a5 5 0 0 0 7.1.1l2-2a5 5 0 0 0-7.1-7.1l-1.1 1.1M14 11a5 5 0 0 0-7.1-.1l-2 2A5 5 0 0 0 12 20l1.1-1.1" /></Icon>,
      render: (r) => (
        <span className="flex items-center gap-3">
          {r.ext !== "url" && (
            <a className="records-link" href={api.fileUrl(r.id, true)} download title="Download this file">
              <Download className="w-3.5 h-3.5" /> Save
            </a>
          )}
          <button type="button" className="records-link" onClick={() => reveal({ file_id: r.id })} title="Show in folder">
            <FolderOpen className="w-3.5 h-3.5" /> Folder
          </button>
          {(r.page_url || r.source_url) && (
            <a className="records-link" href={r.page_url || r.source_url} target="_blank" rel="noreferrer noopener" title="Original page">
              Source <ExternalLink className="w-3 h-3" />
            </a>
          )}
        </span>
      ),
    },
  ]

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-2 h-9 w-full sm:w-72 bg-white/5 rounded-md px-3 text-muted-foreground focus-within:ring-1 focus-within:ring-ring">
          <Search className="w-4 h-4" strokeWidth={1.5} />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search files, courses, sections..."
            className="flex-1 bg-transparent outline-none text-[13px] text-foreground placeholder:text-muted-foreground/50" aria-label="Search documents" />
          {q && <button onClick={() => setQ("")} aria-label="Clear search"><X className="w-3.5 h-3.5" /></button>}
        </label>
        <select value={folder} onChange={(e) => { setFolder(e.target.value); setSelected(new Set()) }}
          className="h-9 max-w-[280px] rounded-md bg-white/5 border-0 px-2.5 text-[13px] text-foreground outline-none focus:ring-1 focus:ring-ring"
          aria-label="Chat folder">
          <option value="" className="bg-[#111113]">All chats</option>
          {(data?.folders ?? []).map((f) => {
            const c = chatLabel(f.folder)
            return <option key={f.folder} value={f.folder} className="bg-[#111113]">{c.title} · {c.stamp} ({f.files})</option>
          })}
        </select>
        <div className="flex items-center rounded-md bg-white/5 p-0.5" role="radiogroup" aria-label="Kind of document">
          {[["", "All"], ["Research papers", "Research papers"], ["Courses", "Courses"]].map(([v, l]) => (
            <button key={v} role="radio" aria-checked={category === v} onClick={() => { setCategory(v); setSelected(new Set()) }}
              className={cn("px-3 h-8 rounded text-[12.5px] transition-colors", category === v ? "bg-white/10 text-foreground" : "text-muted-foreground hover:text-foreground")}>
              {l}
            </button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-2">
          <button onClick={selectNewest} disabled={!rows.length}
            className="h-9 px-3 rounded-md text-[12.5px] text-muted-foreground hover:text-foreground bg-white/5 hover:bg-white/10 flex items-center gap-1.5 disabled:opacity-40"
            title="Select the most recent batch of downloads (one research turn)">
            <Sparkles className="w-3.5 h-3.5" /> Select newest
          </button>
          <button onClick={() => reveal(folder ? { folder } : {})}
            className="h-9 px-3 rounded-md text-[12.5px] text-muted-foreground hover:text-foreground bg-white/5 hover:bg-white/10 flex items-center gap-1.5"
            title={folder ? "Open this chat's folder" : "Open the documents folder"}>
            <FolderOpen className="w-3.5 h-3.5" /> Open folder
          </button>
        </div>
      </div>

      {selRows.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-violet-400/20 bg-violet-500/[0.06] px-3 py-2 animate-in fade-in zoom-in-95 duration-150">
          <span className="text-[13px] text-foreground">
            <b className="font-semibold tabular-nums">{selRows.length}</b> selected · {formatBytes(selBytes)}
          </span>
          <a href={api.zipUrl(selRows.map((r) => r.id))} download
            className="ml-auto h-8 px-3 rounded-md text-[12.5px] font-medium bg-white text-[#0A0A0B] flex items-center gap-1.5 hover:bg-white/90">
            <FileArchive className="w-3.5 h-3.5" /> Download {selRows.length} as ZIP
          </a>
          {selRows.length === 1 && (
            <button onClick={() => reveal({ file_id: selRows[0].id })} className="h-8 px-3 rounded-md text-[12.5px] bg-white/5 hover:bg-white/10 flex items-center gap-1.5">
              <FolderOpen className="w-3.5 h-3.5" /> Show in folder
            </button>
          )}
          {confirmDelete ? (
            <button onClick={del} className="h-8 px-3 rounded-md text-[12.5px] bg-red-500/15 text-red-200 hover:bg-red-500/25 flex items-center gap-1.5">
              <Trash2 className="w-3.5 h-3.5" /> Delete {selRows.length} from disk?
            </button>
          ) : (
            <button onClick={() => setConfirmDelete(true)} className="h-8 px-3 rounded-md text-[12.5px] bg-white/5 hover:bg-white/10 text-muted-foreground hover:text-red-200 flex items-center gap-1.5">
              <Trash2 className="w-3.5 h-3.5" /> Delete
            </button>
          )}
          <button onClick={() => setSelected(new Set())} className="h-8 px-2 rounded-md text-muted-foreground hover:text-foreground" aria-label="Clear selection">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}
      {note && <p className="text-[12.5px] text-muted-foreground">{note}</p>}

      {loading && !data ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground py-10 justify-center"><LoaderIcon className="w-4 h-4 animate-spin" /> Loading documents...</div>
      ) : (
        <RecordsTable<FileRow>
          rows={rows}
          getId={(r) => r.id}
          ariaLabel="Downloaded documents"
          selected={selected}
          onSelectedChange={setSelected}
          defaultSort={{ key: "added", dir: -1 }}
          maxHeight="calc(100vh - 330px)"
          empty={
            <span>
              No documents yet. Research a topic in <b>Standard</b> or <b>Deep</b> mode and the paper PDFs and free course
              materials are saved here, in a folder per chat. <span className="records-muted">(Quick mode only searches.)</span>
            </span>
          }
          primary={{
            label: "Name", width: 320, sortValue: (r) => r.name.toLowerCase(),
            mark: (r) => ({ text: (r.ext || "?").slice(0, 3).toUpperCase(), color: EXT_MARK[r.ext] ?? "#6c6f75" }),
            name: (r) => <span className={cn(!r.exists && "line-through opacity-60")}>{r.title || r.name}</span>,
            title: (r) => `${r.name}${r.exists ? "" : " (missing on disk)"}`,
            onOpen: open,
            footer: <><span className="records-calculation-number">{rows.length}</span> files</>,
          }}
          columns={columns}
        />
      )}
    </div>
  )
}
