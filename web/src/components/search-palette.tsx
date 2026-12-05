import { useEffect, useMemo, useRef, useState } from "react"
import { Command, FileText, Library, MessageSquare, MessageSquarePlus, Search, Settings, X } from "lucide-react"
import { cn } from "@/lib/utils"
import { api, type Chat, type LibraryItem } from "@/lib/api"

type Row =
  | { kind: "action"; id: string; label: string; icon: React.ElementType; run: () => void }
  | { kind: "chat"; chat: Chat }
  | { kind: "doc"; doc: LibraryItem }

// The search overlay from the dashboard-sidebar preview, made real: actions, chat titles, and library documents.
export function SearchPalette({ open, onClose, chats, onOpenChat, onNewChat, onLibrary, onSettings }: {
  open: boolean; onClose: () => void; chats: Chat[]
  onOpenChat: (id: number) => void; onNewChat: () => void; onLibrary: () => void; onSettings: () => void
}) {
  const [q, setQ] = useState("")
  const [docs, setDocs] = useState<LibraryItem[]>([])
  const [loading, setLoading] = useState(false)
  const [sel, setSel] = useState(0)
  const listRef = useRef<HTMLDivElement>(null)

  useEffect(() => { if (open) { setQ(""); setDocs([]); setSel(0) } }, [open])

  useEffect(() => {
    if (!open || q.trim().length < 2) { setDocs([]); return }
    setLoading(true)
    const t = setTimeout(async () => {
      try { setDocs((await api.library(q.trim(), 8)).items) } catch { setDocs([]) } finally { setLoading(false) }
    }, 220)
    return () => clearTimeout(t)
  }, [q, open])

  const rows = useMemo<Row[]>(() => {
    const s = q.trim().toLowerCase()
    const actions: Row[] = [
      { kind: "action", id: "new", label: "New chat", icon: MessageSquarePlus, run: onNewChat },
      { kind: "action", id: "lib", label: "Open library", icon: Library, run: onLibrary },
      { kind: "action", id: "set", label: "Settings & API keys", icon: Settings, run: onSettings },
    ]
    const acts = actions.filter((a) => a.kind === "action" && (!s || a.label.toLowerCase().includes(s)))
    const cs: Row[] = chats.filter((c) => !s || c.title.toLowerCase().includes(s)).slice(0, s ? 8 : 5).map((chat) => ({ kind: "chat", chat }))
    return [...acts, ...cs, ...docs.map((doc): Row => ({ kind: "doc", doc }))]
  }, [q, chats, docs, onNewChat, onLibrary, onSettings])

  useEffect(() => { setSel((i) => Math.min(i, Math.max(0, rows.length - 1))) }, [rows.length])
  useEffect(() => { listRef.current?.querySelector(`[data-idx="${sel}"]`)?.scrollIntoView({ block: "nearest" }) }, [sel])

  const choose = (r: Row | undefined) => {
    if (!r) return
    if (r.kind === "action") r.run()
    else if (r.kind === "chat") onOpenChat(r.chat.id)
    else window.open(r.doc.url, "_blank", "noopener,noreferrer")
    onClose()
  }

  if (!open) return null
  let idx = -1
  const section = (title: string, kind: Row["kind"]) => {
    const items = rows.filter((r) => r.kind === kind)
    if (!items.length) return null
    return (
      <div className="py-1">
        <div className="px-3 pt-2 pb-1 text-[10.5px] font-semibold uppercase tracking-wider text-muted-foreground/50">{title}</div>
        {items.map((r) => {
          idx += 1
          const i = idx
          const active = i === sel
          const base = cn("w-full flex items-center gap-3 px-3 py-2 mx-1 rounded-md text-left text-[13px] transition-colors",
            active ? "bg-white/[0.07] text-foreground" : "text-foreground/75 hover:bg-white/[0.04]")
          if (r.kind === "action") return (
            <button key={r.id} data-idx={i} className={base} style={{ width: "calc(100% - 8px)" }} onMouseEnter={() => setSel(i)} onClick={() => choose(r)}>
              <r.icon className="w-4 h-4 text-muted-foreground" strokeWidth={1.5} /> {r.label}
            </button>
          )
          if (r.kind === "chat") return (
            <button key={`c${r.chat.id}`} data-idx={i} className={base} style={{ width: "calc(100% - 8px)" }} onMouseEnter={() => setSel(i)} onClick={() => choose(r)}>
              <MessageSquare className="w-4 h-4 text-muted-foreground" strokeWidth={1.5} />
              <span className="truncate">{r.chat.title}</span>
            </button>
          )
          return (
            <button key={r.doc.url} data-idx={i} className={cn(base, "items-start")} style={{ width: "calc(100% - 8px)" }} onMouseEnter={() => setSel(i)} onClick={() => choose(r)}>
              <FileText className="w-4 h-4 text-muted-foreground mt-0.5 shrink-0" strokeWidth={1.5} />
              <span className="min-w-0">
                <span className="block truncate">{r.doc.title}</span>
                <span className="block text-[11px] text-muted-foreground/70 truncate">{[r.doc.source, r.doc.year, r.doc.tier].filter(Boolean).join(" · ")}</span>
              </span>
            </button>
          )
        })}
      </div>
    )
  }

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center pt-[12vh] bg-background/40 backdrop-blur-sm px-4">
      <div className="absolute inset-0" onClick={onClose} />
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Search"
        className="relative w-full max-w-xl bg-card border border-border/50 rounded-xl shadow-2xl overflow-hidden animate-in fade-in zoom-in-95 duration-200"
      >
        <div className="flex items-center px-4 border-b border-border/50">
          <Search className="w-[18px] h-[18px] text-muted-foreground/70 mr-3 shrink-0" strokeWidth={1.5} />
          <input
            autoFocus
            value={q}
            onChange={(e) => { setQ(e.target.value); setSel(0) }}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") { e.preventDefault(); setSel((i) => Math.min(rows.length - 1, i + 1)) }
              else if (e.key === "ArrowUp") { e.preventDefault(); setSel((i) => Math.max(0, i - 1)) }
              else if (e.key === "Enter") { e.preventDefault(); choose(rows[sel]) }
              else if (e.key === "Escape") { e.preventDefault(); onClose() }
            }}
            className="flex-1 bg-transparent py-4 outline-none text-[14px] text-foreground placeholder:text-muted-foreground/50"
            placeholder="Search chats, your library, or actions..."
            aria-label="Search"
          />
          {loading && <span className="w-3.5 h-3.5 rounded-full border-2 border-white/15 border-t-violet-400 animate-spin mr-1" />}
          <kbd
            onClick={onClose}
            className="hidden sm:inline-flex items-center justify-center h-5 px-1.5 ml-2 text-[10px] font-medium font-mono text-muted-foreground/70 bg-white/10 border border-white/10 rounded-[4px] cursor-pointer hover:text-foreground hover:bg-white/20 transition-colors"
          >
            ESC
          </kbd>
          <button onClick={onClose} className="ml-3 p-1 rounded-md text-muted-foreground/70 hover:bg-white/10 hover:text-foreground transition-colors" aria-label="Close search">
            <X className="w-[18px] h-[18px]" strokeWidth={1.5} />
          </button>
        </div>
        <div ref={listRef} className="max-h-[55vh] overflow-y-auto pb-1">
          {rows.length === 0 ? (
            <div className="p-2 py-8 flex flex-col items-center justify-center">
              <Command className="w-6 h-6 text-muted-foreground/30 mb-2" strokeWidth={1.5} />
              <p className="text-[13px] text-muted-foreground font-medium">{loading ? "Searching..." : "Nothing found. Try other words."}</p>
            </div>
          ) : (
            <>
              {section("Actions", "action")}
              {section("Chats", "chat")}
              {section("Library", "doc")}
            </>
          )}
        </div>
      </div>
    </div>
  )
}
