"use client";

// Adapted from the AnimatedAIChat component you provided: same look (glass panel, violet glows, mouse-follow glow,
// auto-growing textarea, command palette, typing dots), wired to the research app:
//   - controlled by the parent (onSend / onStop / busy / statusText), "hero" (empty chat) and "docked" variants
//   - commands: /research, /search, /quick, /deep
//   - paperclip imports a real reading list (.bib / .ris / .txt of DOIs, arXiv ids or links)
//   - depth switch (Quick / Standard / Deep)

import * as React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  ArrowUpIcon, BookOpen, Command, FileText, Library, LoaderIcon, Paperclip, Search, Sparkles, Square, Telescope,
  XIcon, Zap,
} from "lucide-react";
import { cn } from "@/lib/utils";
import type { Depth } from "@/lib/api";

interface UseAutoResizeTextareaProps {
  minHeight: number;
  maxHeight?: number;
}

function useAutoResizeTextarea({ minHeight, maxHeight }: UseAutoResizeTextareaProps) {
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const adjustHeight = useCallback(
    (reset?: boolean) => {
      const textarea = textareaRef.current;
      if (!textarea) return;
      textarea.style.height = `${minHeight}px`;
      if (reset) return;
      const newHeight = Math.max(minHeight, Math.min(textarea.scrollHeight, maxHeight ?? Number.POSITIVE_INFINITY));
      textarea.style.height = `${newHeight}px`;
    },
    [minHeight, maxHeight],
  );

  useEffect(() => {
    if (textareaRef.current) textareaRef.current.style.height = `${minHeight}px`;
  }, [minHeight]);

  useEffect(() => {
    const handleResize = () => adjustHeight();
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, [adjustHeight]);

  return { textareaRef, adjustHeight };
}

interface CommandSuggestion {
  icon: React.ReactNode;
  label: string;
  description: string;
  prefix: string;
}

const COMMANDS: CommandSuggestion[] = [
  { icon: <Sparkles className="w-4 h-4" />, label: "Research", description: "Collect papers; Standard/Deep also save PDFs & course files", prefix: "/research" },
  { icon: <Library className="w-4 h-4" />, label: "Search library", description: "Answer only from what's collected", prefix: "/search" },
  { icon: <Zap className="w-4 h-4" />, label: "Quick scan", description: "Fast search only, no downloads", prefix: "/quick" },
  { icon: <Telescope className="w-4 h-4" />, label: "Deep dive", description: "More sources + full documentation download", prefix: "/deep" },
];

const DEPTHS: { id: Depth; label: string; hint: string; lines: string[]; docs: string }[] = [
  {
    id: "quick", label: "Quick", hint: "Context & search only",
    lines: ["~10 results per source", "Abstracts only, fastest"],
    docs: "No documents are downloaded: for answers and searching only.",
  },
  {
    id: "standard", label: "Standard", hint: "Research + documentation",
    lines: ["~25 results per source, full text", "Follows citations of the best papers"],
    docs: "Downloads up to 12 paper PDFs, plus free course materials per topic (1 MIT OCW course, and the best Stanford and NPTEL match: lecture notes, slides, assignments, exams, outlines) into this chat's folder in the Library. Courses download alongside the papers.",
  },
  {
    id: "deep", label: "Deep", hint: "Deep dive + full documentation",
    lines: ["~50 results per source, full text", "Follows more citations (slower)"],
    docs: "Downloads up to 30 paper PDFs, plus 2 MIT OCW courses and the best Stanford and NPTEL match per topic (up to 100 files each) into this chat's folder in the Library.",
  },
];

function DepthButton({ d, active, onClick }: { d: (typeof DEPTHS)[number]; active: boolean; onClick: () => void }) {
  const [show, setShow] = useState(false);
  return (
    <span className="relative" onMouseEnter={() => setShow(true)} onMouseLeave={() => setShow(false)}>
      <button
        type="button"
        role="radio"
        aria-checked={active}
        aria-describedby={`depth-tip-${d.id}`}
        onClick={onClick}
        onFocus={() => setShow(true)}
        onBlur={() => setShow(false)}
        className={cn(
          "px-2 sm:px-2.5 py-1 rounded-md text-xs transition-colors",
          active ? "bg-white/10 text-white/90" : "text-white/40 hover:text-white/70",
        )}
      >
        {d.label}
      </button>
      <AnimatePresence>
        {show && (
          <motion.span
            id={`depth-tip-${d.id}`}
            role="tooltip"
            className="absolute bottom-full left-1/2 -translate-x-1/2 mb-2 w-64 z-50 rounded-lg border border-white/10 bg-[#141416]/95 backdrop-blur-xl shadow-2xl p-3 text-left pointer-events-none"
            initial={{ opacity: 0, y: 4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 4 }}
            transition={{ duration: 0.12 }}
          >
            <span className="block text-[12px] font-medium text-white/90 mb-1">{d.label} · {d.hint}</span>
            {d.lines.map((l) => <span key={l} className="block text-[11.5px] text-white/50 leading-snug">{l}</span>)}
            <span className="mt-2 pt-2 border-t border-white/10 flex gap-1.5 text-[11.5px] leading-snug text-white/70">
              <FileText className={cn("w-3.5 h-3.5 mt-px shrink-0", d.id === "quick" ? "text-white/30" : "text-emerald-300/80")} />
              <span><b className="font-medium text-white/85">Documentation: </b>{d.docs}</span>
            </span>
          </motion.span>
        )}
      </AnimatePresence>
    </span>
  );
}

interface TextareaProps extends React.TextareaHTMLAttributes<HTMLTextAreaElement> {
  containerClassName?: string;
  showRing?: boolean;
}

const Textarea = React.forwardRef<HTMLTextAreaElement, TextareaProps>(
  ({ className, containerClassName, showRing = true, onFocus, onBlur, ...props }, ref) => {
    const [isFocused, setIsFocused] = React.useState(false);
    return (
      <div className={cn("relative", containerClassName)}>
        <textarea
          className={cn(
            "flex min-h-[80px] w-full rounded-md border border-input bg-background px-3 py-2 text-sm",
            "transition-all duration-200 ease-in-out",
            "placeholder:text-muted-foreground",
            "disabled:cursor-not-allowed disabled:opacity-50",
            showRing ? "focus-visible:outline-none focus-visible:ring-0 focus-visible:ring-offset-0" : "",
            className,
          )}
          ref={ref}
          onFocus={(e) => { setIsFocused(true); onFocus?.(e); }}
          onBlur={(e) => { setIsFocused(false); onBlur?.(e); }}
          {...props}
        />
        {showRing && isFocused && (
          <motion.span
            className="absolute inset-0 rounded-md pointer-events-none ring-2 ring-offset-0 ring-violet-500/30"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
          />
        )}
      </div>
    );
  },
);
Textarea.displayName = "Textarea";

export interface Attachment { name: string; status: "importing" | "done" | "error"; note?: string }

export interface AnimatedAIChatProps {
  variant?: "hero" | "docked";
  busy?: boolean;
  stopping?: boolean;
  statusText?: string;
  depth: Depth;
  onDepthChange: (d: Depth) => void;
  onSend: (text: string) => void;
  onStop?: () => void;
  onAttach?: (file: File) => void;
  attachments?: Attachment[];
  onRemoveAttachment?: (index: number) => void;
  examples?: string[];
  disabledReason?: string;
}

export function AnimatedAIChat({
  variant = "hero", busy = false, stopping = false, statusText, depth, onDepthChange, onSend, onStop, onAttach,
  attachments = [], onRemoveAttachment, examples = [], disabledReason,
}: AnimatedAIChatProps) {
  const [value, setValue] = useState("");
  const [activeSuggestion, setActiveSuggestion] = useState<number>(-1);
  const [showCommandPalette, setShowCommandPalette] = useState(false);
  const [recentCommand, setRecentCommand] = useState<string | null>(null);
  const [mousePosition, setMousePosition] = useState({ x: 0, y: 0 });
  const { textareaRef, adjustHeight } = useAutoResizeTextarea({ minHeight: variant === "hero" ? 60 : 48, maxHeight: 200 });
  const [inputFocused, setInputFocused] = useState(false);
  const commandPaletteRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const hero = variant === "hero";

  useEffect(() => {
    if (value.startsWith("/") && !value.includes(" ")) {
      setShowCommandPalette(true);
      const idx = COMMANDS.findIndex((cmd) => cmd.prefix.startsWith(value));
      setActiveSuggestion(idx >= 0 ? idx : -1);
    } else {
      setShowCommandPalette(false);
    }
  }, [value]);

  useEffect(() => {
    if (!inputFocused) return;
    const handleMouseMove = (e: MouseEvent) => setMousePosition({ x: e.clientX, y: e.clientY });
    window.addEventListener("mousemove", handleMouseMove);
    return () => window.removeEventListener("mousemove", handleMouseMove);
  }, [inputFocused]);

  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      const target = event.target as Node;
      const commandButton = document.querySelector("[data-command-button]");
      if (commandPaletteRef.current && !commandPaletteRef.current.contains(target) && !commandButton?.contains(target)) {
        setShowCommandPalette(false);
      }
    };
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  const selectCommandSuggestion = (index: number) => {
    const selected = COMMANDS[index];
    setValue(selected.prefix + " ");
    setShowCommandPalette(false);
    setRecentCommand(selected.label);
    setTimeout(() => setRecentCommand(null), 2500);
    textareaRef.current?.focus();
  };

  const handleSendMessage = () => {
    const text = value.trim();
    if (!text || busy || disabledReason) return;
    onSend(text);
    setValue("");
    adjustHeight(true);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (showCommandPalette) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setActiveSuggestion((p) => (p < COMMANDS.length - 1 ? p + 1 : 0));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setActiveSuggestion((p) => (p > 0 ? p - 1 : COMMANDS.length - 1));
      } else if (e.key === "Tab" || e.key === "Enter") {
        e.preventDefault();
        if (activeSuggestion >= 0) selectCommandSuggestion(activeSuggestion);
      } else if (e.key === "Escape") {
        e.preventDefault();
        setShowCommandPalette(false);
      }
    } else if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      handleSendMessage();
    }
  };

  const canSend = !!value.trim() && !busy && !disabledReason;

  const composer = (
    <motion.div
      className="relative backdrop-blur-2xl bg-white/[0.02] rounded-2xl border border-white/[0.05] shadow-2xl"
      initial={{ scale: 0.98 }}
      animate={{ scale: 1 }}
      transition={{ delay: 0.1 }}
    >
      <AnimatePresence>
        {showCommandPalette && (
          <motion.div
            ref={commandPaletteRef}
            className="absolute left-4 right-4 bottom-full mb-2 backdrop-blur-xl bg-black/90 rounded-lg z-50 shadow-lg border border-white/10 overflow-hidden"
            initial={{ opacity: 0, y: 5 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 5 }}
            transition={{ duration: 0.15 }}
            role="listbox"
          >
            <div className="py-1 bg-black/95">
              {COMMANDS.map((s, index) => (
                <motion.div
                  key={s.prefix}
                  role="option"
                  aria-selected={activeSuggestion === index}
                  className={cn(
                    "flex items-center gap-2 px-3 py-2 text-xs transition-colors cursor-pointer",
                    activeSuggestion === index ? "bg-white/10 text-white" : "text-white/70 hover:bg-white/5",
                  )}
                  onClick={() => selectCommandSuggestion(index)}
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  transition={{ delay: index * 0.03 }}
                >
                  <div className="w-5 h-5 flex items-center justify-center text-white/60">{s.icon}</div>
                  <div className="font-medium">{s.label}</div>
                  <div className="text-white/40 text-xs ml-1">{s.prefix}</div>
                  <div className="text-white/30 text-xs ml-auto hidden sm:block">{s.description}</div>
                </motion.div>
              ))}
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      <AnimatePresence>
        {busy && (
          <motion.div
            className="absolute -top-12 left-1/2 -translate-x-1/2 backdrop-blur-2xl bg-white/[0.03] rounded-full px-4 py-2 shadow-lg border border-white/[0.06] whitespace-nowrap"
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 10 }}
          >
            <div className="flex items-center gap-3">
              <div className="w-8 h-7 rounded-full bg-white/[0.05] flex items-center justify-center">
                <span className="text-xs font-medium text-white/90 mb-0.5">IC</span>
              </div>
              <div className="flex items-center gap-2 text-sm text-white/70 max-w-[60vw] truncate">
                <span className="truncate">{statusText || "Thinking"}</span>
                <TypingDots />
              </div>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      <div className={hero ? "p-4" : "px-3 pt-3"}>
        <Textarea
          ref={textareaRef}
          value={value}
          onChange={(e) => { setValue(e.target.value); adjustHeight(); }}
          onKeyDown={handleKeyDown}
          onFocus={() => setInputFocused(true)}
          onBlur={() => setInputFocused(false)}
          placeholder={disabledReason || (hero ? "Ask about any research topic, or type / for commands..." : "Ask a follow-up, or / for commands...")}
          aria-label="Message"
          containerClassName="w-full"
          className={cn(
            "w-full px-4 py-3 resize-none bg-transparent border-none text-white/90 text-sm",
            "focus:outline-none placeholder:text-white/25",
            hero ? "min-h-[60px]" : "min-h-[48px]",
          )}
          style={{ overflow: "hidden" }}
          showRing={false}
        />
      </div>

      <AnimatePresence>
        {attachments.length > 0 && (
          <motion.div
            className="px-4 pb-3 flex gap-2 flex-wrap"
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            exit={{ opacity: 0, height: 0 }}
          >
            {attachments.map((file, index) => (
              <motion.div
                key={file.name + index}
                className={cn(
                  "flex items-center gap-2 text-xs bg-white/[0.03] py-1.5 px-3 rounded-lg",
                  file.status === "error" ? "text-red-300/80" : "text-white/70",
                )}
                initial={{ opacity: 0, scale: 0.9 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0, scale: 0.9 }}
                title={file.note}
              >
                {file.status === "importing" ? <LoaderIcon className="w-3 h-3 animate-spin" /> : <FileText className="w-3 h-3" />}
                <span>{file.name}</span>
                {file.note && <span className="text-white/40">· {file.note}</span>}
                <button
                  type="button"
                  onClick={() => onRemoveAttachment?.(index)}
                  className="text-white/40 hover:text-white transition-colors"
                  aria-label={`Remove ${file.name}`}
                >
                  <XIcon className="w-3 h-3" />
                </button>
              </motion.div>
            ))}
          </motion.div>
        )}
      </AnimatePresence>

      <div className={cn("border-t border-white/[0.05] flex items-center justify-between gap-3", hero ? "p-4" : "px-3 py-2.5")}>
        <div className="flex items-center gap-1.5 min-w-0">
          <input
            ref={fileRef}
            type="file"
            accept=".bib,.ris,.txt,.csv"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) onAttach?.(f);
              e.target.value = "";
            }}
          />
          <motion.button
            type="button"
            onClick={() => fileRef.current?.click()}
            whileTap={{ scale: 0.94 }}
            title="Import a reading list (.bib, .ris, or a .txt of DOIs / arXiv ids / links)"
            aria-label="Import a reading list"
            className="p-2 text-white/40 hover:text-white/90 rounded-lg transition-colors relative group"
          >
            <Paperclip className="w-4 h-4" />
            <span className="absolute inset-0 bg-white/[0.05] rounded-lg opacity-0 group-hover:opacity-100 transition-opacity" />
          </motion.button>
          <motion.button
            type="button"
            data-command-button
            onClick={(e) => { e.stopPropagation(); setShowCommandPalette((p) => !p); }}
            whileTap={{ scale: 0.94 }}
            title="Commands"
            aria-label="Commands"
            className={cn(
              "p-2 text-white/40 hover:text-white/90 rounded-lg transition-colors relative group",
              showCommandPalette && "bg-white/10 text-white/90",
            )}
          >
            <Command className="w-4 h-4" />
            <span className="absolute inset-0 bg-white/[0.05] rounded-lg opacity-0 group-hover:opacity-100 transition-opacity" />
          </motion.button>

          <div className="ml-0.5 sm:ml-1 flex items-center rounded-lg bg-white/[0.03] p-0.5 shrink-0" role="radiogroup" aria-label="Research depth">
            {DEPTHS.map((d) => (
              <DepthButton key={d.id} d={d} active={depth === d.id} onClick={() => onDepthChange(d.id)} />
            ))}
          </div>

          <AnimatePresence>
            {recentCommand && (
              <motion.span
                className="text-xs text-violet-300/80 ml-2 hidden sm:inline"
                initial={{ opacity: 0, x: -4 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0 }}
              >
                {recentCommand}
              </motion.span>
            )}
          </AnimatePresence>
        </div>

        {busy ? (
          <motion.button
            type="button"
            onClick={onStop}
            disabled={stopping}
            whileTap={{ scale: 0.98 }}
            aria-label={stopping ? "Stopping" : "Stop"}
            className="px-3 sm:px-4 py-2 rounded-lg text-sm font-medium flex items-center gap-2 shrink-0 bg-white/[0.08] text-white/80 hover:bg-white/[0.12] disabled:opacity-60 disabled:cursor-default transition-all"
          >
            {stopping ? <LoaderIcon className="w-3.5 h-3.5 animate-spin" /> : <Square className="w-3.5 h-3.5 fill-current" />}
            <span className="hidden sm:inline">{stopping ? "Stopping" : "Stop"}</span>
          </motion.button>
        ) : (
          <motion.button
            type="button"
            onClick={handleSendMessage}
            whileHover={{ scale: 1.01 }}
            whileTap={{ scale: 0.98 }}
            disabled={!canSend}
            className={cn(
              "px-3 sm:px-4 py-2 rounded-lg text-sm font-medium transition-all flex items-center gap-2 shrink-0",
              canSend ? "bg-white text-[#0A0A0B] shadow-lg shadow-white/10" : "bg-white/[0.05] text-white/40",
            )}
          >
            <ArrowUpIcon className="w-4 h-4" />
            <span className="hidden sm:inline">Send</span>
          </motion.button>
        )}
      </div>
    </motion.div>
  );

  return (
    <div
      className={cn(
        "flex flex-col w-full items-center text-white relative",
        hero ? "min-h-full justify-center p-6 overflow-hidden" : "px-4 pb-4 pt-12",
      )}
    >
      {hero && (
        <div className="absolute inset-0 w-full h-full overflow-hidden pointer-events-none">
          <div className="absolute top-0 left-1/4 w-96 h-96 bg-violet-500/10 rounded-full mix-blend-normal filter blur-[128px] animate-pulse" />
          <div className="absolute bottom-0 right-1/4 w-96 h-96 bg-indigo-500/10 rounded-full mix-blend-normal filter blur-[128px] animate-pulse [animation-delay:700ms]" />
          <div className="absolute top-1/4 right-1/3 w-64 h-64 bg-fuchsia-500/10 rounded-full mix-blend-normal filter blur-[96px] animate-pulse [animation-delay:1000ms]" />
        </div>
      )}

      <div className={cn("w-full mx-auto relative", hero ? "max-w-2xl" : "max-w-3xl")}>
        {hero ? (
          <motion.div
            className="relative z-10 space-y-10"
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.6, ease: "easeOut" }}
          >
            <div className="text-center space-y-3">
              <motion.div
                initial={{ opacity: 0, y: 10 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 0.2, duration: 0.5 }}
                className="inline-block"
              >
                <h1 className="text-3xl font-medium tracking-tight bg-clip-text text-transparent bg-gradient-to-r from-white/90 to-white/40 pb-1">
                  What do you want to research?
                </h1>
                <motion.div
                  className="h-px bg-gradient-to-r from-transparent via-white/20 to-transparent"
                  initial={{ width: 0, opacity: 0 }}
                  animate={{ width: "100%", opacity: 1 }}
                  transition={{ delay: 0.5, duration: 0.8 }}
                />
              </motion.div>
              <motion.p className="text-sm text-white/40" initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 0.3 }}>
                I split your request into topics, collect papers and lecture notes for each, and answer with sources.
              </motion.p>
            </div>

            {composer}

            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-center gap-2">
                {COMMANDS.map((s, index) => (
                  <motion.button
                    key={s.prefix}
                    type="button"
                    onClick={() => selectCommandSuggestion(index)}
                    className="flex items-center gap-2 px-3 py-2 bg-white/[0.02] hover:bg-white/[0.05] rounded-lg text-sm text-white/60 hover:text-white/90 transition-all relative group border border-white/[0.05]"
                    initial={{ opacity: 0, y: 10 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{ delay: index * 0.1 }}
                  >
                    {s.icon}
                    <span>{s.label}</span>
                  </motion.button>
                ))}
              </div>
              {examples.length > 0 && (
                <div className="grid sm:grid-cols-2 gap-2 pt-2">
                  {examples.map((ex, i) => (
                    <motion.button
                      key={ex}
                      type="button"
                      onClick={() => { setValue(ex); requestAnimationFrame(() => { adjustHeight(); textareaRef.current?.focus(); }); }}
                      className="text-left text-[13px] leading-snug text-white/50 hover:text-white/85 bg-white/[0.015] hover:bg-white/[0.04] border border-white/[0.04] rounded-xl px-3.5 py-3 transition-colors flex gap-2.5"
                      initial={{ opacity: 0, y: 8 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{ delay: 0.35 + i * 0.07 }}
                    >
                      {i % 2 ? <BookOpen className="w-4 h-4 mt-0.5 shrink-0 text-white/30" /> : <Search className="w-4 h-4 mt-0.5 shrink-0 text-white/30" />}
                      <span>{ex}</span>
                    </motion.button>
                  ))}
                </div>
              )}
            </div>
          </motion.div>
        ) : (
          <div className="relative z-10">{composer}</div>
        )}
      </div>

      {inputFocused && (
        <motion.div
          className="fixed top-0 left-0 w-[50rem] h-[50rem] rounded-full pointer-events-none z-0 opacity-[0.02] bg-gradient-to-r from-violet-500 via-fuchsia-500 to-indigo-500 blur-[96px]"
          animate={{ x: mousePosition.x - 400, y: mousePosition.y - 400 }}
          transition={{ type: "spring", damping: 25, stiffness: 150, mass: 0.5 }}
        />
      )}
    </div>
  );
}

export function TypingDots() {
  return (
    <div className="flex items-center ml-1">
      {[1, 2, 3].map((dot) => (
        <motion.div
          key={dot}
          className="w-1.5 h-1.5 bg-white/90 rounded-full mx-0.5"
          initial={{ opacity: 0.3 }}
          animate={{ opacity: [0.3, 0.9, 0.3], scale: [0.85, 1.1, 0.85] }}
          transition={{ duration: 1.2, repeat: Infinity, delay: dot * 0.15, ease: "easeInOut" }}
          style={{ boxShadow: "0 0 4px rgba(255, 255, 255, 0.3)" }}
        />
      ))}
    </div>
  );
}
