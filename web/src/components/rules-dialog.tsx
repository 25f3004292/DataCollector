import { useEffect, useState } from "react"
import { AnimatePresence, motion } from "framer-motion"
import { BookOpen, CheckCircle2, GraduationCap, ScrollText, X, XCircle } from "lucide-react"
import { cn } from "@/lib/utils"

/** Shown name of the app (window title, welcome screen, rules). */
export const APP_NAME = "Research Collector"

const MAY = [
  "Read, study and take notes from everything you collect",
  "Ask the AI questions about your library for your own learning and research",
  "Use the Tutor to learn from the materials",
  "Quote and cite papers and course materials, with attribution",
  "Train or fine-tune a model for non-commercial research on openly licensed documents (build-corpus does this by default)",
]
const MAY_NOT = [
  "Sell, rent or put collected documents (or a model trained on them) behind a paywall",
  "Re-publish or host other people's papers and course files, unless their licence allows it",
  "Remove authors' names, licences or attribution",
  "Train on NoDerivatives (ND) or unknown-licence documents and share the result",
  "Use the app to get around paywalls, logins, robots.txt or bot protection",
]

/** The in-app rule book: shown once on first launch (must be accepted) and any time from Settings. */
export function RulesDialog({ open, mustAccept, onAccept, onClose }: {
  open: boolean; mustAccept: boolean; onAccept: () => Promise<void> | void; onClose: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [showFull, setShowFull] = useState(false)

  useEffect(() => {
    if (!open || mustAccept) return
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose()
    window.addEventListener("keydown", esc)
    return () => window.removeEventListener("keydown", esc)
  }, [open, mustAccept, onClose])

  const accept = async () => {
    setBusy(true)
    try { await onAccept() } finally { setBusy(false) }
  }

  return (
    <AnimatePresence>
      {open && (
        <motion.div className="fixed inset-0 z-[60] grid place-items-center p-4" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
          <div className="absolute inset-0 bg-black/70 backdrop-blur-sm" onClick={mustAccept ? undefined : onClose} />
          <motion.div
            role="dialog" aria-modal="true" aria-labelledby="rules-title"
            className="relative w-full max-w-2xl max-h-[90vh] overflow-y-auto rounded-2xl border border-white/[0.07] bg-[#111113]/95 backdrop-blur-2xl shadow-2xl"
            initial={{ y: 16, scale: 0.98 }} animate={{ y: 0, scale: 1 }} exit={{ y: 16, scale: 0.98 }}
          >
            {mustAccept && !showFull ? (
              <Welcome busy={busy} onContinue={accept} onReadRules={() => setShowFull(true)} />
            ) : (<>
            <div className="flex items-center justify-between px-6 pt-5 pb-2">
              <div className="flex items-center gap-2">
                <ScrollText className="w-5 h-5 text-violet-300" />
                <h2 id="rules-title" className="text-lg font-medium text-white/90">Rules & privacy</h2>
              </div>
              {!mustAccept && (
                <button onClick={onClose} className="p-1.5 rounded-md text-white/40 hover:text-white hover:bg-white/5" aria-label="Close rules">
                  <X className="w-4 h-4" />
                </button>
              )}
            </div>
            <p className="px-6 text-[13px] text-white/50 leading-relaxed">
              {APP_NAME} is free, open-source software for <b className="text-white/75">personal, non-commercial study and research</b>.
              The documents it collects belong to their authors and keep their own licences. This app's MIT licence covers only its code.
            </p>

            <div className="grid sm:grid-cols-2 gap-3 px-6 pt-4">
              <List title="You may" items={MAY} ok />
              <List title="You may not" items={MAY_NOT} />
            </div>

            <div className="px-6 pt-4 space-y-3 text-[13px] text-white/55 leading-relaxed">
              <div className="rounded-xl border border-amber-400/15 bg-amber-400/[0.04] px-4 py-3">
                <div className="text-amber-200/90 font-medium mb-1">About the AI (Gemini free tier)</div>
                On Google's free tier, what you send may be used to improve Google's products and may be read by human reviewers.
                Don't paste anything private. To respect licences, the app sends the <b className="text-white/75">full text only of openly licensed
                documents</b> (CC0, public domain, CC BY, CC BY-SA); for the rest the AI sees just the title and a short abstract.
                You can change this in Settings → AI & licences. Gemini requires users to be 18 or older.
              </div>
              <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-4 py-3">
                <div className="text-white/80 font-medium mb-1">Your privacy</div>
                Everything (your library, chats, notes and API keys) stays in the data folder on this PC. The dashboard only
                listens on 127.0.0.1. The only things that leave your PC are searches and downloads from paper and course sites, and
                your questions plus document text sent to the AI provider you configured.
              </div>
              <p className="text-[12px] text-white/35">
                Full details: USAGE_RULES.md and PRIVACY.md in the project folder. This is a plain-language summary, not legal advice;
                check each document's own licence when in doubt.
              </p>
            </div>

            {mustAccept ? (
              <div className="px-6 py-5 mt-2 border-t border-white/[0.05] flex items-center justify-between gap-3">
                <button onClick={() => setShowFull(false)} className="text-[13px] text-white/50 hover:text-white/80">← Back</button>
                <button
                  onClick={accept} disabled={busy}
                  className="rounded-lg px-4 py-2 text-sm font-medium bg-white text-[#0A0A0B] disabled:bg-white/[0.06] disabled:text-white/30"
                >
                  {busy ? "Saving..." : "Continue"}
                </button>
              </div>
            ) : <div className="h-5" />}
            </>)}
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}

function List({ title, items, ok }: { title: string; items: string[]; ok?: boolean }) {
  const Icon = ok ? CheckCircle2 : XCircle
  return (
    <div className={cn("rounded-xl border px-4 py-3", ok ? "border-emerald-400/15 bg-emerald-400/[0.03]" : "border-red-400/15 bg-red-400/[0.03]")}>
      <div className={cn("text-sm font-medium mb-2", ok ? "text-emerald-200/90" : "text-red-200/90")}>{title}</div>
      <ul className="space-y-1.5">
        {items.map((t) => (
          <li key={t} className="flex gap-2 text-[12.5px] text-white/60 leading-snug">
            <Icon className={cn("w-3.5 h-3.5 mt-0.5 shrink-0", ok ? "text-emerald-300/70" : "text-red-300/70")} />{t}
          </li>
        ))}
      </ul>
    </div>
  )
}

/** First-launch screen: what the app does, the licence terms, one Continue button. */
function Welcome({ busy, onContinue, onReadRules }: { busy: boolean; onContinue: () => void; onReadRules: () => void }) {
  return (
    <div className="px-7 pt-7 pb-6">
      <div className="flex items-center gap-2.5">
        <div className="grid place-items-center w-9 h-9 rounded-xl bg-violet-400/15">
          <BookOpen className="w-5 h-5 text-violet-300" />
        </div>
        <h2 id="rules-title" className="text-xl font-medium text-white/90">Welcome to {APP_NAME}</h2>
      </div>

      <p className="mt-4 text-[14px] text-white/70 leading-relaxed">
        Tell {APP_NAME} what you want to learn. It finds research papers and free course material from open
        research APIs and top universities, such as <b className="text-white/85">MIT OpenCourseWare</b>,{" "}
        <b className="text-white/85">Stanford</b> and <b className="text-white/85">NPTEL (IITs)</b>, and organises
        them into a searchable library you can chat with and learn from.
      </p>

      <div className="mt-5 rounded-xl border border-amber-400/20 bg-amber-400/[0.05] px-4 py-3.5 space-y-2.5 text-[13.5px] text-white/75 leading-relaxed">
        <div className="flex gap-2.5">
          <ScrollText className="w-4 h-4 mt-0.5 shrink-0 text-amber-200/80" />
          <span>
            The material it collects belongs to its authors and universities and comes with its own licence. For example,
            MIT OpenCourseWare is licensed CC BY-NC-SA. <b className="text-white/90">Commercial use of this material is not allowed.</b>
          </span>
        </div>
        <div className="flex gap-2.5">
          <GraduationCap className="w-4 h-4 mt-0.5 shrink-0 text-amber-200/80" />
          <span>Use {APP_NAME} and everything it collects <b className="text-white/90">only for personal, educational purposes</b>.</span>
        </div>
      </div>

      <p className="mt-4 text-[12px] text-white/40 leading-relaxed">
        By continuing you agree to these terms and confirm you are 18 or older (required for the Gemini AI).
        Your library, chats and keys stay on this computer.
      </p>

      <div className="mt-5 flex items-center justify-between gap-3">
        <button onClick={onReadRules} className="text-[13px] text-violet-300/80 hover:text-violet-200 underline-offset-2 hover:underline">
          Read the full rules & privacy
        </button>
        <button
          onClick={onContinue} disabled={busy} autoFocus
          className="rounded-lg px-5 py-2 text-sm font-medium bg-white text-[#0A0A0B] disabled:bg-white/[0.06] disabled:text-white/30"
        >
          {busy ? "Saving..." : "Continue"}
        </button>
      </div>
    </div>
  )
}
