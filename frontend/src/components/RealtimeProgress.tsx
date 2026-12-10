"use client";

import {
  CheckCircle2,
  Globe,
  Loader2,
  Search,
  Sparkles,
  Scale,
  AlertTriangle,
} from "lucide-react";
import type { MessageStatus, ScrapedPage } from "@/types/bank";

const STEPS: { key: MessageStatus; label: string }[] = [
  { key: "refining", label: "Afinar consulta" },
  { key: "searching", label: "Google Grounding" },
  { key: "scraping", label: "PDF por banco" },
  { key: "analyzing", label: "Comparar tasas" },
  { key: "evaluating", label: "Evaluar calidad" },
];

const ORDER: Record<MessageStatus, number> = {
  pending: 0,
  refining: 1,
  searching: 2,
  scraping: 3,
  analyzing: 4,
  evaluating: 5,
  completed: 6,
  failed: -1,
};

interface Props {
  status: MessageStatus;
  detail?: string | null;
  refinedQuery?: string | null;
  scrapedPages?: ScrapedPage[];
}

export function RealtimeProgress({
  status,
  detail,
  refinedQuery,
  scrapedPages = [],
}: Props) {
  const currentIdx = ORDER[status] ?? 0;

  if (status === "failed") {
    return (
      <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3.5 text-xs text-rose-200">
        <div className="flex items-center gap-2 font-medium text-rose-300">
          <AlertTriangle className="h-4 w-4" />
          Error durante el flujo
        </div>
        {detail && <p className="mt-1 text-rose-200/80">{detail}</p>}
      </div>
    );
  }

  return (
    <div className="space-y-3 rounded-2xl border border-slate-800 bg-slate-950/60 p-4">
      <div className="flex items-center gap-2 text-xs font-medium text-emerald-300">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        <span>{detail || "Procesando consulta en tiempo real..."}</span>
      </div>

      <div className="grid grid-cols-5 gap-1.5">
        {STEPS.map((step, i) => {
          const stepNum = i + 1;
          const isDone = currentIdx > stepNum;
          const isActive = currentIdx === stepNum;
          return (
            <div
              key={step.key}
              className={`flex items-center gap-1.5 rounded-lg border px-2 py-1.5 text-[11px] transition ${
                isDone
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                  : isActive
                    ? "border-sky-500/50 bg-sky-500/10 text-sky-200"
                    : "border-slate-800 bg-slate-900/50 text-slate-500"
              }`}
            >
              {isDone ? (
                <CheckCircle2 className="h-3 w-3 shrink-0 text-emerald-400" />
              ) : isActive ? (
                <Loader2 className="h-3 w-3 shrink-0 animate-spin text-sky-400" />
              ) : step.key === "refining" ? (
                <Sparkles className="h-3 w-3 shrink-0" />
              ) : step.key === "searching" ? (
                <Search className="h-3 w-3 shrink-0" />
              ) : step.key === "scraping" ? (
                <Globe className="h-3 w-3 shrink-0" />
              ) : (
                <Scale className="h-3 w-3 shrink-0" />
              )}
              <span className="truncate">{step.label}</span>
            </div>
          );
        })}
      </div>

      {refinedQuery && (
        <div className="rounded-lg bg-slate-900/80 px-3 py-2 text-[11px] text-slate-400">
          <span className="font-medium text-slate-300">Consulta afinada:</span>{" "}
          {refinedQuery}
        </div>
      )}

      {scrapedPages.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {scrapedPages.map((page) => (
            <a
              key={page.id}
              href={page.url}
              target="_blank"
              rel="noreferrer"
              className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] ${
                page.scrape_status === "failed"
                  ? "border-amber-500/30 bg-amber-500/10 text-amber-300"
                  : "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
              }`}
            >
              <Globe className="h-3 w-3" />
              <span className="max-w-[180px] truncate">
                {page.bank_name || page.url}
              </span>
              <span className="opacity-70">({page.scrape_status})</span>
            </a>
          ))}
        </div>
      )}
    </div>
  );
}
