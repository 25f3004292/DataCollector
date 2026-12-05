import { useEffect, useRef, useState } from "react"
import { AnimatePresence, motion } from "framer-motion"
import { ArrowDown, ArrowUp, CheckCircle2, ExternalLink, KeyRound, LoaderIcon, Plus, Power, ScrollText, ShieldCheck, Trash2, UserRound, X, Zap } from "lucide-react"
import { cn } from "@/lib/utils"
import { api, type AiTextPolicy, type ApiKey, type Status } from "@/lib/api"

const STATUS: Record<ApiKey["status"], { label: string; cls: string }> = {
  ok: { label: "Working", cls: "text-emerald-300 bg-emerald-400/10" },
  unused: { label: "Ready", cls: "text-sky-300 bg-sky-400/10" },
  cooling: { label: "Cooling down", cls: "text-amber-300 bg-amber-400/10" },
  invalid: { label: "Rejected", cls: "text-red-300 bg-red-400/10" },
  disabled: { label: "Off", cls: "text-white/40 bg-white/5" },
}

export function SettingsDialog({ open, onClose, status, onChanged, profileName, onProfileName, focus, onShowRules }: {
  open: boolean; onClose: () => void; status: Status | null; onChanged: () => void
  profileName: string; onProfileName: (name: string) => void; focus?: "profile" | "keys"; onShowRules: () => void
}) {
  const [keys, setKeys] = useState<ApiKey[]>([])
  const [newKey, setNewKey] = useState("")
  const [newLabel, setNewLabel] = useState("")
  const [busy, setBusy] = useState<string | null>(null)
  const [msg, setMsg] = useState<{ id?: string; ok: boolean; text: string } | null>(null)
  const [chatModel, setChatModel] = useState("")
  const [fastModel, setFastModel] = useState("")
  const [name, setName] = useState(profileName)
  const keysRef = useRef<HTMLElement>(null)

  const refresh = async () => { try { setKeys(await api.keys()) } catch { /* server offline */ } }

  useEffect(() => {
    if (!open) return
    refresh()
    setName(profileName)
    if (focus === "keys") setTimeout(() => keysRef.current?.scrollIntoView({ block: "start" }), 60)
    setChatModel(status?.gemini_model ?? "")
    setFastModel(status?.gemini_fast_model ?? "")
    setMsg(null)
    const t = setInterval(refresh, 5000) // live cool-down countdowns
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose()
    window.addEventListener("keydown", esc)
    return () => { clearInterval(t); window.removeEventListener("keydown", esc) }
  }, [open]) // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (id: string, fn: () => Promise<unknown>, ok?: string) => {
    setBusy(id)
    setMsg(null)
    try {
      await fn()
      if (ok) setMsg({ id, ok: true, text: ok })
      await refresh()
      onChanged()
    } catch (e) {
      setMsg({ id, ok: false, text: (e as Error).message })
    } finally {
      setBusy(null)
    }
  }

  const add = () => run("add", async () => {
    await api.addKey(newKey.trim(), newLabel.trim())
    setNewKey("")
    setNewLabel("")
  }, "Key added. It's used in the order shown; the next one takes over if it fails.")

  const test = (k: ApiKey) => run(k.id, async () => {
    const r = await api.testKey(k.id)
    setMsg({ id: k.id, ok: r.ok, text: r.ok ? `Works (${r.ms} ms)` : `Failed: ${r.error}` })
    await refresh()
  })

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          className="fixed inset-0 z-50 grid place-items-center p-4"
          initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
        >
          <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" onClick={onClose} />
          <motion.div
            role="dialog"
            aria-modal="true"
            aria-labelledby="settings-title"
            className="relative w-full max-w-xl max-h-[88vh] overflow-y-auto rounded-2xl border border-white/[0.07] bg-[#111113]/95 backdrop-blur-2xl shadow-2xl"
            initial={{ y: 16, scale: 0.98 }} animate={{ y: 0, scale: 1 }} exit={{ y: 16, scale: 0.98 }}
          >
            <div className="flex items-center justify-between px-6 pt-5 pb-3">
              <h2 id="settings-title" className="text-lg font-medium text-white/90">Profile & settings</h2>
              <button onClick={onClose} className="p-1.5 rounded-md text-white/40 hover:text-white hover:bg-white/5" aria-label="Close settings">
                <X className="w-4 h-4" />
              </button>
            </div>

            <section className="px-6 pb-5">
              <div className="flex items-center gap-2 mb-3">
                <UserRound className="w-4 h-4 text-violet-300" />
                <h3 className="text-sm font-medium text-white/85">Profile</h3>
              </div>
              <div className="flex items-center gap-3">
                <div className="w-11 h-11 rounded-[8px] bg-primary text-primary-foreground grid place-items-center text-base font-semibold shadow-sm shrink-0">
                  {(name.trim().charAt(0) || "?").toUpperCase()}
                </div>
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  onBlur={() => name.trim() && onProfileName(name.trim())}
                  onKeyDown={(e) => e.key === "Enter" && name.trim() && onProfileName(name.trim())}
                  placeholder="Your name"
                  maxLength={40}
                  className="flex-1 rounded-lg bg-white/[0.04] border border-white/[0.06] px-3 py-2 text-sm text-white/85 placeholder:text-white/25 outline-none focus:border-violet-400/40"
                  aria-label="Your name"
                />
              </div>
            </section>

            <section ref={keysRef} className="px-6 pb-5 pt-5 border-t border-white/[0.05] scroll-mt-4">
              <div className="flex items-center gap-2 mb-1">
                <KeyRound className="w-4 h-4 text-violet-300" />
                <h3 className="text-sm font-medium text-white/85">Gemini API keys</h3>
              </div>
              <p className="text-[13px] text-white/45 mb-4 leading-relaxed">
                Add one or more free keys. Requests use the first working key; when a key hits its rate limit,
                gets rejected or stops responding, the next one takes over automatically, and the first comes back
                after a short cool-down. Keys are saved only in your data folder on this PC.{" "}
                <a href="https://aistudio.google.com/apikey" target="_blank" rel="noreferrer noopener" className="text-violet-300 hover:underline inline-flex items-center gap-0.5">
                  Get a free key <ExternalLink className="w-3 h-3" />
                </a>
              </p>

              <div className="space-y-2">
                {keys.length === 0 && (
                  <div className="rounded-xl border border-dashed border-white/10 px-4 py-5 text-center text-[13px] text-white/40">
                    No keys yet. Add your first one below.
                  </div>
                )}
                {keys.map((k, i) => {
                  const st = STATUS[k.status]
                  const dash = k.source === "dashboard"
                  return (
                    <div key={k.id} className={cn("rounded-xl border px-3 py-2.5", k.enabled ? "border-white/[0.07] bg-white/[0.02]" : "border-white/[0.04] opacity-60")}>
                      <div className="flex items-center gap-2">
                        <span className="w-5 text-xs text-white/30 tabular-nums">{i + 1}.</span>
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="text-sm text-white/85 truncate">{k.label || "Key"}</span>
                            <span className={cn("text-[10.5px] px-1.5 py-0.5 rounded-md font-medium", st.cls)}>
                              {st.label}{k.status === "cooling" && k.cooldown_s ? ` · ${k.cooldown_s}s` : ""}
                            </span>
                            {!dash && <span className="text-[10.5px] text-white/30">from .env</span>}
                          </div>
                          <div className="text-[11.5px] text-white/35 font-mono">{k.masked} · {k.calls} calls{k.failures ? ` · ${k.failures} failed` : ""}</div>
                        </div>
                        <div className="flex items-center">
                          <KeyBtn label="Test this key" onClick={() => test(k)} disabled={busy === k.id}>
                            {busy === k.id ? <LoaderIcon className="w-3.5 h-3.5 animate-spin" /> : <Zap className="w-3.5 h-3.5" />}
                          </KeyBtn>
                          {dash && <KeyBtn label="Move up" onClick={() => run(k.id, () => api.moveKey(k.id, -1))}><ArrowUp className="w-3.5 h-3.5" /></KeyBtn>}
                          {dash && <KeyBtn label="Move down" onClick={() => run(k.id, () => api.moveKey(k.id, 1))}><ArrowDown className="w-3.5 h-3.5" /></KeyBtn>}
                          <KeyBtn label={k.enabled ? "Turn off" : "Turn on"} onClick={() => run(k.id, () => api.updateKey(k.id, { enabled: !k.enabled }))}>
                            <Power className={cn("w-3.5 h-3.5", k.enabled && "text-emerald-300/80")} />
                          </KeyBtn>
                          {dash && <KeyBtn label="Remove" danger onClick={() => run(k.id, () => api.deleteKey(k.id))}><Trash2 className="w-3.5 h-3.5" /></KeyBtn>}
                        </div>
                      </div>
                      {k.last_error && k.status !== "ok" && (
                        <div className="mt-1.5 ml-7 text-[11.5px] text-amber-200/60 line-clamp-2">{k.last_error}</div>
                      )}
                      {msg?.id === k.id && (
                        <div className={cn("mt-1.5 ml-7 text-[12px]", msg.ok ? "text-emerald-300/90" : "text-red-300/90")}>{msg.text}</div>
                      )}
                    </div>
                  )
                })}
              </div>

              <div className="mt-3 rounded-xl border border-white/[0.07] bg-black/20 p-3 space-y-2">
                <div className="flex gap-2">
                  <input
                    value={newLabel}
                    onChange={(e) => setNewLabel(e.target.value)}
                    placeholder="Name (optional)"
                    className="w-32 shrink-0 rounded-lg bg-white/[0.04] border border-white/[0.06] px-3 py-2 text-sm text-white/85 placeholder:text-white/25 outline-none focus:border-violet-400/40"
                    maxLength={40}
                  />
                  <input
                    value={newKey}
                    onChange={(e) => setNewKey(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && newKey.trim() && add()}
                    type="password"
                    autoComplete="off"
                    placeholder="Paste your Gemini API key (with or without quotes)"
                    className="flex-1 min-w-0 rounded-lg bg-white/[0.04] border border-white/[0.06] px-3 py-2 text-sm text-white/85 placeholder:text-white/25 outline-none focus:border-violet-400/40 font-mono"
                    aria-label="Gemini API key"
                  />
                  <button
                    onClick={add}
                    disabled={!newKey.trim() || busy === "add"}
                    className="shrink-0 flex items-center gap-1.5 rounded-lg px-3 py-2 text-sm font-medium bg-white text-[#0A0A0B] disabled:bg-white/[0.06] disabled:text-white/30"
                  >
                    {busy === "add" ? <LoaderIcon className="w-4 h-4 animate-spin" /> : <Plus className="w-4 h-4" />} Add
                  </button>
                </div>
                {msg?.id === "add" && (
                  <div className={cn("flex items-center gap-1.5 text-[12px]", msg.ok ? "text-emerald-300/90" : "text-red-300/90")}>
                    {msg.ok && <CheckCircle2 className="w-3.5 h-3.5" />} {msg.text}
                  </div>
                )}
              </div>
            </section>

            <section className="px-6 pb-5 border-t border-white/[0.05] pt-5">
              <div className="flex items-center gap-2 mb-1">
                <ShieldCheck className="w-4 h-4 text-violet-300" />
                <h3 className="text-sm font-medium text-white/85">AI & licences</h3>
              </div>
              <p className="text-[13px] text-white/45 mb-3 leading-relaxed">
                Which document text the AI may read. On Gemini's free tier Google may use what you send to improve its products,
                so by default only openly licensed documents are sent in full.
              </p>
              <div className="space-y-2">
                {([
                  ["open-only", "Openly licensed only (recommended)", "Full text for CC0, public domain, CC BY and CC BY-SA. Others: title and a short abstract."],
                  ["all", "All documents", "Full text of everything. Only choose this on a paid Gemini key, or if you've checked the licences."],
                ] as [AiTextPolicy, string, string][]).map(([v, label, help]) => {
                  const on = (status?.ai_text_policy ?? "open-only") === v
                  return (
                    <button
                      key={v} type="button" disabled={busy === "policy"}
                      onClick={() => !on && run("policy", () => api.saveAiTextPolicy(v))}
                      className={cn("w-full text-left rounded-xl border px-3 py-2.5 transition-colors",
                        on ? "border-violet-400/40 bg-violet-400/[0.06]" : "border-white/[0.07] bg-white/[0.02] hover:bg-white/[0.04]")}
                      aria-pressed={on}
                    >
                      <div className="flex items-center gap-2 text-sm text-white/85">
                        <span className={cn("w-3.5 h-3.5 rounded-full border grid place-items-center", on ? "border-violet-300" : "border-white/25")}>
                          {on && <span className="w-1.5 h-1.5 rounded-full bg-violet-300" />}
                        </span>
                        {label}
                      </div>
                      <div className="text-[12px] text-white/40 ml-5.5 pl-0.5 mt-0.5">{help}</div>
                    </button>
                  )
                })}
              </div>
              {msg?.id === "policy" && !msg.ok && <div className="text-[12px] text-red-300/90 mt-2">{msg.text}</div>}
              <button onClick={onShowRules} className="mt-3 inline-flex items-center gap-1.5 text-[13px] text-violet-300 hover:underline">
                <ScrollText className="w-3.5 h-3.5" /> Read the rules & privacy summary
              </button>
            </section>

            <section className="px-6 pb-6 border-t border-white/[0.05] pt-5">
              <h3 className="text-sm font-medium text-white/85 mb-1">Models</h3>
              <p className="text-[13px] text-white/45 mb-3">Both are on Gemini's free tier. The bulk model does the many small jobs (ranking, reading page layouts).</p>
              <div className="grid grid-cols-2 gap-3">
                <label className="space-y-1.5">
                  <span className="text-xs text-white/50">Chat answers</span>
                  <input value={chatModel} onChange={(e) => setChatModel(e.target.value)} className="w-full rounded-lg bg-white/[0.04] border border-white/[0.06] px-3 py-2 text-sm text-white/85 outline-none focus:border-violet-400/40 font-mono" />
                </label>
                <label className="space-y-1.5">
                  <span className="text-xs text-white/50">Bulk work</span>
                  <input value={fastModel} onChange={(e) => setFastModel(e.target.value)} className="w-full rounded-lg bg-white/[0.04] border border-white/[0.06] px-3 py-2 text-sm text-white/85 outline-none focus:border-violet-400/40 font-mono" />
                </label>
              </div>
              <div className="flex items-center justify-between mt-4">
                <span className="text-[12px] text-white/30 truncate pr-3" title={status?.home}>Data folder: {status?.home}</span>
                <button
                  onClick={() => run("models", () => api.saveModels(chatModel.trim(), fastModel.trim()), "Saved")}
                  disabled={busy === "models"}
                  className="rounded-lg px-4 py-2 text-sm font-medium bg-white/[0.08] text-white/85 hover:bg-white/[0.12]"
                >
                  {msg?.id === "models" ? (msg.ok ? "Saved" : "Error") : "Save models"}
                </button>
              </div>
              {msg?.id === "models" && !msg.ok && <div className="text-[12px] text-red-300/90 mt-2">{msg.text}</div>}
            </section>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}

function KeyBtn({ children, label, onClick, disabled, danger }: {
  children: React.ReactNode; label: string; onClick: () => void; disabled?: boolean; danger?: boolean
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title={label}
      aria-label={label}
      className={cn("w-7 h-7 grid place-items-center rounded-md text-white/40 hover:bg-white/[0.07] disabled:opacity-50", danger ? "hover:text-red-300" : "hover:text-white/90")}
    >
      {children}
    </button>
  )
}
