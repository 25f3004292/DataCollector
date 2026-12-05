import { useEffect, useRef, useState } from "react"
import { AnimatePresence, motion } from "framer-motion"
import { BookOpen, CheckCircle2, ChevronDown, Circle, FileText, GraduationCap, LoaderIcon, PlayCircle, Upload, X } from "lucide-react"
import { cn } from "@/lib/utils"
import { api, type TutorCourse, type TutorProfile } from "@/lib/api"

const MATERIAL_TYPES = ".pdf,.docx,.pptx,.txt,.md"
const MAX_FILE_MB = 20

function fileToBase64(f: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader()
    r.onload = () => resolve(String(r.result).replace(/^data:[^,]*,/, ""))
    r.onerror = () => reject(new Error("Couldn't read that file"))
    r.readAsDataURL(f)
  })
}

const LEVEL_EXAMPLES = [
  "2nd-year data science student; done the maths foundations and some Python",
  "Software engineer, comfortable with Python, rusty on statistics",
  "High-school student, curious, no programming yet",
]

/** Asked once per course: the goal and who the learner is. Remembered for the next course. */
export function TutorSetupDialog({ open, onClose, onStart }: {
  open: boolean; onClose: () => void; onStart: (p: TutorProfile) => Promise<void>
}) {
  const [p, setP] = useState<TutorProfile>(() => {
    try { return { goal: "", level: "", known: "", style: "", collect: true, ...JSON.parse(localStorage.getItem("ic-tutor") || "{}"), } }
    catch { return { goal: "", level: "", known: "", style: "", collect: true } }
  })
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState("")
  const [material, setMaterial] = useState("")
  const [materialName, setMaterialName] = useState("")
  const [showPaste, setShowPaste] = useState(false)
  const [reading, setReading] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)

  const closeRef = useRef(onClose)
  closeRef.current = onClose
  // reset only when the dialog opens (not on every parent re-render, which would wipe what's being typed)
  useEffect(() => {
    if (!open) return
    setErr("")
    setP((x) => ({ ...x, goal: "" }))
    setMaterial(""); setMaterialName(""); setShowPaste(false)
    const esc = (e: KeyboardEvent) => e.key === "Escape" && closeRef.current()
    window.addEventListener("keydown", esc)
    return () => window.removeEventListener("keydown", esc)
  }, [open])

  const pickFile = async (f: File | undefined) => {
    if (!f) return
    if (f.size > MAX_FILE_MB * 1024 * 1024) { setErr(`That file is over ${MAX_FILE_MB} MB.`); return }
    setReading(true); setErr("")
    try {
      const r = await api.extractMaterial(f.name, await fileToBase64(f))
      setMaterial(r.text); setMaterialName(r.filename); setShowPaste(false)
      if (r.truncated) setErr("That file is long, so only the first part was read.")
    } catch (e) { setErr((e as Error).message) } finally {
      setReading(false)
      if (fileRef.current) fileRef.current.value = ""
    }
  }

  const ready = !!(p.goal.trim() || material.trim())
  const start = async () => {
    if (!ready) return
    setBusy(true); setErr("")
    try {
      localStorage.setItem("ic-tutor", JSON.stringify({ level: p.level, known: p.known, style: p.style, collect: p.collect }))
      await onStart({ ...p, material: material.trim(), material_name: materialName })
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }

  const field = "w-full rounded-lg bg-white/[0.04] border border-white/[0.06] px-3 py-2 text-sm text-white/85 placeholder:text-white/25 outline-none focus:border-violet-400/40"
  return (
    <AnimatePresence>
      {open && (
        <motion.div className="fixed inset-0 z-50 grid place-items-center p-4" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
          <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" onClick={onClose} />
          <motion.div
            role="dialog" aria-modal="true" aria-labelledby="tutor-title"
            className="relative w-full max-w-lg max-h-[90vh] overflow-y-auto rounded-2xl border border-white/[0.07] bg-[#111113]/95 backdrop-blur-2xl shadow-2xl"
            initial={{ y: 16, scale: 0.98 }} animate={{ y: 0, scale: 1 }} exit={{ y: 16, scale: 0.98 }}
          >
            <div className="flex items-center justify-between px-6 pt-5 pb-1">
              <div className="flex items-center gap-2">
                <GraduationCap className="w-5 h-5 text-violet-300" />
                <h2 id="tutor-title" className="text-lg font-medium text-white/90">New course with the Tutor</h2>
              </div>
              <button onClick={onClose} className="p-1.5 rounded-md text-white/40 hover:text-white hover:bg-white/5" aria-label="Close">
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="px-6 text-[13px] text-white/45 leading-relaxed">
              Tell the tutor once what you want and where you're starting from. It checks what your library covers,
              merges overlapping documents, skips what you already know, and teaches the rest as a conversation.
            </p>
            <div className="px-6 pt-4 pb-5 space-y-3.5">
              <label className="block space-y-1.5">
                <span className="text-xs text-white/60">
                  What do you want to learn? {!material && <span className="text-red-300/70">*</span>}
                </span>
                <textarea
                  autoFocus rows={2} value={p.goal} onChange={(e) => setP({ ...p, goal: e.target.value })}
                  onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) start() }}
                  placeholder={material ? "Optional: e.g. focus on what's likely in my board exam"
                    : "e.g. Understand transformers well enough to fine-tune one for text classification"}
                  className={cn(field, "resize-none")} maxLength={400}
                />
              </label>
              <div className="space-y-1.5">
                <span className="text-xs text-white/60">Your own material (optional)</span>
                <p className="text-[11.5px] text-white/35 leading-relaxed">
                  A chapter PDF, Word notes, a question paper, a syllabus or a roadmap. The tutor keeps every topic in it.
                  Files are read on your computer.
                </p>
                {material ? (
                  <div className="flex items-center gap-2 rounded-lg border border-violet-400/20 bg-violet-400/[0.05] px-3 py-2">
                    <FileText className="w-4 h-4 text-violet-300 shrink-0" />
                    <span className="text-[13px] text-white/80 truncate flex-1">{materialName || "Pasted text"}</span>
                    <span className="text-[11px] text-white/40 tabular-nums shrink-0">{material.length.toLocaleString()} chars</span>
                    <button type="button" onClick={() => { setMaterial(""); setMaterialName("") }}
                      className="p-1 rounded text-white/40 hover:text-white hover:bg-white/5" aria-label="Remove material">
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                ) : (
                  <div className="flex flex-wrap gap-2">
                    <input ref={fileRef} type="file" accept={MATERIAL_TYPES} className="hidden"
                      onChange={(e) => pickFile(e.target.files?.[0])} />
                    <button type="button" disabled={reading} onClick={() => fileRef.current?.click()}
                      className="flex items-center gap-1.5 text-[12.5px] px-3 py-1.5 rounded-lg bg-white/[0.05] text-white/70 hover:text-white hover:bg-white/[0.09] disabled:opacity-50">
                      {reading ? <LoaderIcon className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
                      {reading ? "Reading file..." : "Upload a file"}
                    </button>
                    <button type="button" onClick={() => setShowPaste((s) => !s)}
                      className="text-[12.5px] px-3 py-1.5 rounded-lg bg-white/[0.05] text-white/70 hover:text-white hover:bg-white/[0.09]">
                      {showPaste ? "Hide paste box" : "Paste text"}
                    </button>
                  </div>
                )}
                {showPaste && !materialName && (
                  <textarea rows={5} value={material} onChange={(e) => setMaterial(e.target.value)}
                    placeholder="Paste notes, a list of important topics, a roadmap or a question paper"
                    className={cn(field, "resize-y text-[12.5px]")} maxLength={60000} />
                )}
              </div>
              <label className="block space-y-1.5">
                <span className="text-xs text-white/60">About you: your level or background</span>
                <input value={p.level} onChange={(e) => setP({ ...p, level: e.target.value })} placeholder={LEVEL_EXAMPLES[0]} className={field} maxLength={400} />
                <div className="flex flex-wrap gap-1.5 pt-0.5">
                  {LEVEL_EXAMPLES.map((x) => (
                    <button key={x} type="button" onClick={() => setP({ ...p, level: x })}
                      className="text-[11px] px-2 py-1 rounded-md bg-white/[0.04] text-white/45 hover:text-white/80 hover:bg-white/[0.07] text-left">
                      {x}
                    </button>
                  ))}
                </div>
              </label>
              <div className="grid sm:grid-cols-2 gap-3">
                <label className="block space-y-1.5">
                  <span className="text-xs text-white/60">Already know (optional)</span>
                  <input value={p.known} onChange={(e) => setP({ ...p, known: e.target.value })} placeholder="e.g. linear regression, NumPy" className={field} maxLength={400} />
                </label>
                <label className="block space-y-1.5">
                  <span className="text-xs text-white/60">Teaching style (optional)</span>
                  <input value={p.style} onChange={(e) => setP({ ...p, style: e.target.value })} placeholder="e.g. lots of analogies, exam-focused" className={field} maxLength={200} />
                </label>
              </div>
              <label className="flex items-start gap-2.5 text-[13px] text-white/65 cursor-pointer">
                <input type="checkbox" checked={p.collect} onChange={(e) => setP({ ...p, collect: e.target.checked })} className="mt-0.5 accent-violet-400 w-4 h-4 shrink-0" />
                <span>If my library is thin on a topic, collect papers for it first <span className="text-white/35">(takes a few minutes)</span></span>
              </label>
              {err && <div className="text-[12.5px] text-red-300/90">{err}</div>}
              <div className="flex justify-end pt-1">
                <button
                  onClick={start} disabled={!ready || busy || reading}
                  className="flex items-center gap-1.5 rounded-lg px-4 py-2 text-sm font-medium bg-white text-[#0A0A0B] disabled:bg-white/[0.06] disabled:text-white/30"
                >
                  {busy ? <LoaderIcon className="w-4 h-4 animate-spin" /> : <PlayCircle className="w-4 h-4" />} Build my course
                </button>
              </div>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}

/** Course outline with progress; click a module to jump to it. */
export function CoursePanel({ course, busy, onJump }: { course: TutorCourse | null; busy: boolean; onJump: (i: number) => void }) {
  const [open, setOpen] = useState(true)
  const syl = course?.syllabus
  if (!course) return null
  const total = syl?.modules.length ?? 0
  const done = syl?.modules.filter((m) => m.done).length ?? 0
  return (
    <div className="max-w-3xl mx-auto px-4 md:px-6 pt-4">
      <div className="rounded-2xl border border-white/[0.07] bg-white/[0.02]">
        <button onClick={() => setOpen((o) => !o)} className="w-full flex items-center gap-3 px-4 py-3 text-left" aria-expanded={open}>
          <GraduationCap className="w-4.5 h-4.5 text-violet-300 shrink-0" />
          <div className="flex-1 min-w-0">
            <div className="text-sm text-white/85 truncate">{syl?.title ?? "Planning your course..."}</div>
            {syl && (
              <div className="flex items-center gap-2 mt-1">
                <div className="h-1 flex-1 max-w-48 rounded-full bg-white/[0.06] overflow-hidden">
                  <div className="h-full bg-violet-400/80 transition-all" style={{ width: `${total ? (done / total) * 100 : 0}%` }} />
                </div>
                <span className="text-[11px] text-white/40 tabular-nums">{done}/{total} modules</span>
              </div>
            )}
          </div>
          <ChevronDown className={cn("w-4 h-4 text-white/40 transition-transform", open && "rotate-180")} />
        </button>
        {open && syl && (
          <div className="px-4 pb-3.5 space-y-1">
            {syl.assumed_known.length > 0 && (
              <p className="text-[12px] text-white/40 pb-1.5">Assumed you know: {syl.assumed_known.join(", ")}</p>
            )}
            {syl.modules.map((m, i) => {
              const current = i === course.module
              return (
                <button
                  key={i} type="button" disabled={busy || current} onClick={() => onJump(i)}
                  title={current ? "Current module" : busy ? "Wait for the tutor to finish" : "Jump to this module"}
                  className={cn("w-full flex items-start gap-2.5 rounded-lg px-2.5 py-2 text-left transition-colors",
                    current ? "bg-violet-400/[0.08]" : "hover:bg-white/[0.04] disabled:hover:bg-transparent")}
                >
                  {m.done ? <CheckCircle2 className="w-4 h-4 mt-0.5 text-emerald-300/80 shrink-0" />
                    : current ? <PlayCircle className="w-4 h-4 mt-0.5 text-violet-300 shrink-0" />
                      : <Circle className="w-4 h-4 mt-0.5 text-white/20 shrink-0" />}
                  <div className="min-w-0 flex-1">
                    <div className={cn("text-[13px]", current ? "text-white/90" : "text-white/65")}>{i + 1}. {m.title}</div>
                    {current && m.summary && <div className="text-[12px] text-white/40 mt-0.5">{m.summary}</div>}
                  </div>
                  {m.docs.length > 0 && (
                    <span className="flex items-center gap-1 text-[11px] text-white/30 shrink-0 mt-0.5" title={m.docs.map((d) => d.title).join("\n")}>
                      <BookOpen className="w-3 h-3" />{m.docs.length}
                    </span>
                  )}
                </button>
              )
            })}
            {syl.coverage.some((c) => c.docs === 0) && (
              <p className="text-[11.5px] text-amber-200/50 pt-1.5">
                Not in your library yet: {syl.coverage.filter((c) => c.docs === 0).map((c) => c.topic).join(", ")}. Taught from general knowledge.
              </p>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

export const TUTOR_REPLIES = ["Continue", "Simpler please", "Give me an example", "Quiz me", "Skip this module"]

export function QuickReplies({ onSend, disabled }: { onSend: (t: string) => void; disabled: boolean }) {
  return (
    <div className="max-w-3xl mx-auto px-4 md:px-6 pb-2 flex flex-wrap gap-1.5">
      {TUTOR_REPLIES.map((t) => (
        <button key={t} type="button" disabled={disabled} onClick={() => onSend(t)}
          className="text-[12px] px-2.5 py-1 rounded-full border border-white/[0.08] bg-white/[0.03] text-white/60 hover:text-white/90 hover:bg-white/[0.07] disabled:opacity-40">
          {t}
        </button>
      ))}
    </div>
  )
}
