"use client";

import { useState } from "react";
import { ThumbsUp, ThumbsDown, Check, Send } from "lucide-react";
import { submitMessageFeedback } from "@/lib/api";

interface Props {
  messageId: string;
  accessToken: string;
  langsmithRunId?: string | null;
  initialScore?: -1 | 1 | null;
  initialComment?: string | null;
}

export function FeedbackBar({
  messageId,
  accessToken,
  langsmithRunId,
  initialScore = null,
  initialComment = null,
}: Props) {
  const [selected, setSelected] = useState<-1 | 1 | null>(initialScore);
  const [comment, setComment] = useState(initialComment || "");
  const [showComment, setShowComment] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedInfo, setSavedInfo] = useState<string | null>(null);

  async function handleVote(score: -1 | 1) {
    setSelected(score);
    setShowComment(true);
    setSaving(true);
    setSavedInfo(null);
    try {
      const res = await submitMessageFeedback(accessToken, {
        message_id: messageId,
        score,
        comment: comment.trim() || undefined,
      });
      setSavedInfo(
        res.langsmith_synced
          ? "Feedback guardado en Supabase y LangSmith"
          : "Feedback guardado en Supabase"
      );
    } catch {
      setSavedInfo("Error enviando feedback");
    } finally {
      setSaving(false);
    }
  }

  async function handleCommentSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!selected) return;
    await handleVote(selected);
    setShowComment(false);
  }

  return (
    <div className="mt-3 border-t border-slate-800/80 pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-[11px] text-slate-400">
            ¿Te sirvió esta respuesta?
          </span>
          <button
            type="button"
            disabled={saving}
            onClick={() => handleVote(1)}
            className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-xs transition ${
              selected === 1
                ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
                : "border-slate-800 bg-slate-900 text-slate-400 hover:border-slate-700 hover:text-slate-200"
            }`}
          >
            <ThumbsUp className="h-3.5 w-3.5" />
            Útil
          </button>
          <button
            type="button"
            disabled={saving}
            onClick={() => handleVote(-1)}
            className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-xs transition ${
              selected === -1
                ? "border-rose-500/50 bg-rose-500/15 text-rose-300"
                : "border-slate-800 bg-slate-900 text-slate-400 hover:border-slate-700 hover:text-slate-200"
            }`}
          >
            <ThumbsDown className="h-3.5 w-3.5" />
            Mejorar
          </button>
          {savedInfo && (
            <span className="inline-flex items-center gap-1 text-[11px] text-emerald-400">
              <Check className="h-3 w-3" />
              {savedInfo}
            </span>
          )}
        </div>

        {langsmithRunId && (
          <span className="font-mono text-[10px] text-slate-500">
            trace: {langsmithRunId.slice(0, 8)}
          </span>
        )}
      </div>

      {showComment && (
        <form onSubmit={handleCommentSubmit} className="mt-2 flex gap-2">
          <input
            type="text"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            placeholder="Comentario opcional para mejorar el grafo en LangSmith..."
            className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-200 placeholder-slate-500 outline-none focus:border-emerald-500"
          />
          <button
            type="submit"
            disabled={saving}
            className="inline-flex items-center gap-1 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
          >
            <Send className="h-3 w-3" />
            Enviar
          </button>
        </form>
      )}
    </div>
  );
}
