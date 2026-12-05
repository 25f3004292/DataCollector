import { useMemo, useState } from "react"
import ReactMarkdown from "react-markdown"
import remarkGfm from "remark-gfm"
import { motion } from "framer-motion"
import { AlertTriangle, Check, ChevronDown, Copy, ExternalLink, FolderOpen, GraduationCap, Layers, Library } from "lucide-react"
import { cn } from "@/lib/utils"
import { api, type FilesSummary, type Plan, type Source, type StatRow } from "@/lib/api"

export interface TopicProgress {
  name: string; query: string; status: "waiting" | "running" | "done"
  added?: number; fetched?: number; known?: number; wanted?: number; rows?: StatRow[]; seconds?: number
}

export interface TurnView {
  plan?: Plan
  topics: TopicProgress[]
  logs: string[]
  sources: Source[]
  text: string
  status?: string
  error?: string
  live: boolean
  cancelled?: boolean
  model?: string
  stopping?: boolean
  files?: FilesSummary
  filesLive?: { count: number; bytes: number; last: string }
}

export function UserMessage({ content }: { content: string }) {
  return (
    <motion.div className="flex justify-end" initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }}>
      <div className="max-w-[82%] rounded-2xl rounded-br-md bg-white/[0.06] border border-white/[0.06] px-4 py-2.5 text-[15px] text-white/90 whitespace-pre-wrap break-words">
        {content}
      </div>
    </motion.div>
  )
}

export function AssistantMessage({ view, onOpenLibrary }: { view: TurnView; onOpenLibrary?: () => void }) {
  const intent = view.plan?.intent
  const showResearch = !!view.plan && (intent === "collect" || intent === "search") && view.plan.topics.length > 0
  return (
    <motion.div className="space-y-4" initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }}>
      {showResearch && <ResearchCard view={view} />}
      {(view.files?.saved || view.filesLive?.count) ? <FilesCard view={view} onOpenLibrary={onOpenLibrary} /> : null}
      {view.live && !view.text && !showResearch && view.status && (
        <div className="flex items-center gap-2.5 text-sm text-white/50">
          <span className="w-3.5 h-3.5 rounded-full border-2 border-white/15 border-t-violet-400 animate-spin" />
          {view.stopping ? "Stopping..." : view.status}
        </div>
      )}
      {view.sources.length > 0 && <SourceGrid sources={view.sources} title={intent === "question" ? "From your library" : "Sources"} />}
      {view.error && (
        <div className="flex gap-2 items-start rounded-xl border border-red-400/20 bg-red-500/[0.06] px-3.5 py-2.5 text-sm text-red-200/90">
          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
          <span>{view.error}</span>
        </div>
      )}
      {(view.text || (view.live && view.sources.length > 0)) && (
        <Answer text={view.text} sources={view.sources} streaming={view.live} />
      )}
      {!view.live && view.text && <MessageTools text={view.text} model={view.model} />}
    </motion.div>
  )
}

function ResearchCard({ view }: { view: TurnView }) {
  const [open, setOpen] = useState(false)
  const plan = view.plan!
  const done = view.topics.filter((t) => t.status === "done").length
  const added = view.topics.reduce((a, t) => a + (t.added ?? 0), 0)
  const known = view.topics.reduce((a, t) => a + (t.known ?? 0), 0)
  const collecting = plan.intent === "collect"
  const n = plan.topics.length
  const what = plan.more ? `more on ${n} topic${n > 1 ? "s" : ""}` : `${n} topic${n > 1 ? "s" : ""}`
  const head = view.live
    ? (view.stopping ? "Stopping..." : view.status || (collecting ? `Researching ${what}` : "Searching your library"))
    : view.cancelled
      ? `Stopped · ${added} new document${added === 1 ? "" : "s"} kept`
      : collecting
        ? `Researched ${what} · ${added} new document${added === 1 ? "" : "s"}${known ? ` · ${known} already in library` : ""}`
        : `Searched your library for ${n} topic${n > 1 ? "s" : ""}`
  return (
    <div className="rounded-2xl border border-white/[0.06] bg-white/[0.02] backdrop-blur-xl">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="w-full flex items-center gap-3 px-4 py-3 text-left"
        aria-expanded={open}
      >
        {view.live ? (
          <span className="w-4 h-4 rounded-full border-2 border-white/15 border-t-violet-400 animate-spin shrink-0" />
        ) : (
          <Layers className="w-4 h-4 text-violet-300/80 shrink-0" />
        )}
        <span className="flex-1 text-sm text-white/75 truncate">{head}</span>
        {collecting && view.live && <span className="text-xs text-white/35 tabular-nums">{done}/{plan.topics.length}</span>}
        <ChevronDown className={cn("w-4 h-4 text-white/35 transition-transform", open && "rotate-180")} />
      </button>
      <div className="px-4 pb-3 space-y-1.5">
        {view.topics.map((t, i) => (
          <div key={i} className="flex items-center gap-3 rounded-lg bg-white/[0.025] px-3 py-2">
            <span className={cn(
              "w-2 h-2 rounded-full shrink-0",
              t.status === "done" ? "bg-emerald-400/80" : t.status === "running" ? "bg-violet-400 animate-pulse" : "bg-white/15",
            )} />
            <span className="text-sm text-white/85 font-medium truncate">{t.name}</span>
            <span className="text-xs text-white/30 truncate hidden md:inline">"{t.query}"</span>
            <span className="ml-auto text-xs text-white/45 tabular-nums whitespace-nowrap">
              {t.status === "done" && collecting && <>
                +{t.added ?? 0}{t.wanted ? ` of ${t.wanted}` : ""} new
                {t.known ? ` · ${t.known} already had` : ""} · {t.fetched ?? 0} found{t.seconds ? ` · ${t.seconds}s` : ""}
              </>}
              {t.status === "done" && !collecting && <Check className="w-3.5 h-3.5 text-emerald-400/80" />}
              {t.status === "running" && "collecting..."}
              {t.status === "waiting" && "queued"}
            </span>
          </div>
        ))}
      </div>
      {open && (
        <div className="px-4 pb-4 space-y-3">
          {view.topics.some((t) => t.rows?.length) && (
            <div className="grid gap-3 md:grid-cols-2">
              {view.topics.filter((t) => t.rows?.length).map((t, i) => (
                <div key={i} className="rounded-lg border border-white/[0.05] p-2.5">
                  <div className="text-xs font-medium text-white/60 mb-1.5">{t.name}</div>
                  <table className="w-full text-xs tabular-nums">
                    <tbody>
                      {t.rows!.map((r) => (
                        <tr key={r.source} className="text-white/45">
                          <td className="py-0.5 pr-2">{r.source}</td>
                          <td className="text-right pr-2">{r.fetched} found</td>
                          <td className="text-right pr-2">{r.added} new</td>
                          <td className="text-amber-300/70 truncate max-w-[140px]" title={r.error}>{r.error ? "!" : ""}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ))}
            </div>
          )}
          {view.logs.length > 0 && (
            <pre className="max-h-56 overflow-auto rounded-lg bg-black/40 border border-white/[0.05] p-3 text-[11.5px] leading-relaxed text-white/45 whitespace-pre-wrap font-mono">
              {view.logs.join("\n")}
            </pre>
          )}
        </div>
      )}
    </div>
  )
}

function fmtBytes(n: number) {
  return n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`
}

function FilesCard({ view, onOpenLibrary }: { view: TurnView; onOpenLibrary?: () => void }) {
  const f = view.files
  const live = view.live && !f
  const count = f?.saved ?? view.filesLive?.count ?? 0
  const bytes = f?.bytes ?? view.filesLive?.bytes ?? 0
  return (
    <div className="rounded-2xl border border-emerald-400/15 bg-emerald-500/[0.04] px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        {live ? (
          <span className="w-4 h-4 rounded-full border-2 border-white/15 border-t-emerald-400 animate-spin shrink-0" />
        ) : (
          <FolderOpen className="w-4 h-4 text-emerald-300/80 shrink-0" />
        )}
        <span className="text-sm text-white/80">
          {live ? "Saving documents... " : "Saved "}
          <b className="font-semibold tabular-nums">{count}</b> file{count === 1 ? "" : "s"} · {fmtBytes(bytes)}
          {f && f.papers ? <span className="text-white/45"> · {f.papers} paper PDF{f.papers === 1 ? "" : "s"}</span> : null}
        </span>
        {!live && (
          <span className="ml-auto flex items-center gap-1.5">
            {onOpenLibrary && (
              <button onClick={onOpenLibrary} className="h-7 px-2.5 rounded-md text-[12px] bg-white/[0.06] hover:bg-white/[0.1] text-white/80 flex items-center gap-1.5">
                <Library className="w-3.5 h-3.5" /> Open in Library
              </button>
            )}
            {f?.folder && (
              <button onClick={() => api.reveal({ folder: f.folder })} className="h-7 px-2.5 rounded-md text-[12px] bg-white/[0.06] hover:bg-white/[0.1] text-white/80 flex items-center gap-1.5">
                <FolderOpen className="w-3.5 h-3.5" /> Open folder
              </button>
            )}
          </span>
        )}
      </div>
      {live && view.filesLive?.last && <div className="mt-1.5 text-[12px] text-white/40 truncate">{view.filesLive.last}</div>}
      {f && f.courses.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {f.courses.map((c) => (
            <a key={c.name} href={c.url} target="_blank" rel="noreferrer noopener" title={`${c.name} · ${c.license}`}
              className="flex items-center gap-1.5 rounded-md bg-white/[0.04] hover:bg-white/[0.07] px-2 py-1 text-[12px] text-white/70">
              <GraduationCap className="w-3.5 h-3.5 text-emerald-300/70" /> {c.name}
              <span className="text-white/35 tabular-nums">{c.files} files</span>
            </a>
          ))}
        </div>
      )}
      {f && f.failed > 0 && (
        <div className="mt-1.5 text-[11.5px] text-white/35">{f.failed} item{f.failed === 1 ? "" : "s"} had no open download (paywalled or blocked) and were skipped.</div>
      )}
    </div>
  )
}

function SourceGrid({ sources, title = "Sources" }: { sources: Source[]; title?: string }) {
  const [all, setAll] = useState(false)
  const shown = all ? sources : sources.slice(0, 6)
  return (
    <div>
      <div className="flex items-center justify-between mb-2">
        <h4 className="text-[11px] font-semibold uppercase tracking-wider text-white/35">
          {title}
          {sources.some((s) => s.collected_now) && (
            <span className="ml-2 normal-case tracking-normal font-normal text-emerald-300/70">
              {sources.filter((s) => s.collected_now).length} newly collected
            </span>
          )}
        </h4>
        {sources.length > 6 && (
          <button type="button" onClick={() => setAll((a) => !a)} className="text-xs text-white/40 hover:text-white/75">
            {all ? "Show fewer" : `Show all ${sources.length}`}
          </button>
        )}
      </div>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        {shown.map((s) => (
          <a
            key={s.n}
            id={`src-${s.n}`}
            href={s.url}
            target="_blank"
            rel="noreferrer noopener"
            className="group flex gap-2.5 rounded-xl border border-white/[0.06] bg-white/[0.02] hover:bg-white/[0.04] hover:border-violet-400/30 px-3 py-2.5 transition-colors min-w-0"
            title={s.snippet || s.title}
          >
            <span className="w-5 h-5 shrink-0 rounded-md bg-violet-500/15 text-violet-200 text-[11px] font-bold grid place-items-center">{s.n}</span>
            <span className="min-w-0">
              <span className="block text-[13px] leading-snug text-white/80 line-clamp-2">{s.title}</span>
              <span className="flex items-center gap-1.5 text-[11px] text-white/35 mt-0.5 min-w-0">
                {s.collected_now && <span className="shrink-0 px-1 rounded bg-emerald-400/15 text-emerald-300 text-[10px] font-medium">new</span>}
                <span className="truncate">{[s.source, s.year, s.tier, s.topic].filter(Boolean).join(" · ")}</span>
              </span>
            </span>
            <ExternalLink className="w-3 h-3 text-white/20 group-hover:text-white/50 shrink-0 mt-1" />
          </a>
        ))}
      </div>
    </div>
  )
}

function Answer({ text, sources, streaming }: { text: string; sources: Source[]; streaming: boolean }) {
  const byN = useMemo(() => new Map(sources.map((s) => [s.n, s])), [sources])
  // turn [3] / [1][4] / [2, 5] into links the renderer shows as citation chips
  const md = useMemo(
    () => text.replace(/\[\[\s*module complete\s*\]\]/gi, "").replace(/\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\](?!\()/g, (_m, nums: string) =>
      nums.split(/\s*,\s*/).map((n) => `[${n}](#cite-${n})`).join("")),
    [text],
  )
  return (
    <div className={cn("prose-chat", streaming && "caret")}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) => {
            const m = href?.match(/^#cite-(\d+)$/)
            if (m) {
              const s = byN.get(Number(m[1]))
              return (
                <a
                  href={s?.url ?? "#"}
                  target="_blank"
                  rel="noreferrer noopener"
                  title={s ? `${s.title} (${[s.source, s.year].filter(Boolean).join(", ")})` : undefined}
                  className="!no-underline inline-grid place-items-center min-w-[18px] h-[18px] px-1 mx-[1px] rounded-[5px] bg-violet-500/15 !text-violet-200 text-[10.5px] font-bold align-[2px] leading-none hover:bg-violet-500/40"
                >
                  {m[1]}
                </a>
              )
            }
            return <a href={href} target="_blank" rel="noreferrer noopener">{children}</a>
          },
        }}
      >
        {md}
      </ReactMarkdown>
    </div>
  )
}

function MessageTools({ text, model }: { text: string; model?: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="flex items-center gap-1">
      <button
        type="button"
        onClick={async () => {
          await navigator.clipboard.writeText(text)
          setCopied(true)
          setTimeout(() => setCopied(false), 1500)
        }}
        className="flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-white/35 hover:text-white/75 hover:bg-white/[0.05]"
      >
        {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
        {copied ? "Copied" : "Copy"}
      </button>
      {model && <span className="text-[11px] text-white/25 ml-1">answered by {model}</span>}
    </div>
  )
}
