"use client";

import { ExternalLink, CheckCircle2, Globe, Sparkles } from "lucide-react";
import { MarkdownText } from "@/components/MarkdownText";
import type {
  BankComparisonData,
  EvaluationFeedback,
  ScrapedPage,
} from "@/types/bank";

interface Props {
  data: BankComparisonData | null;
  evaluation: EvaluationFeedback | null;
  scrapedPages?: ScrapedPage[];
}

function isPdfUrl(url: string) {
  return /\.pdf(?:[?#]|$)/i.test(url);
}

function SourceLink({ url, label }: { url: string; label: string }) {
  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 whitespace-nowrap text-sky-400 hover:underline"
    >
      {label} <ExternalLink className="h-3 w-3" />
    </a>
  );
}

export function BankComparisonCard({
  data,
  evaluation,
  scrapedPages = [],
}: Props) {
  const options = data?.options || [];
  const recommendations = data?.recommendations || [];
  const showWebSource = options.some(
    (option) => option.source_url && !option.tariff_month && !isPdfUrl(option.source_url),
  );

  return (
    <div className="mt-4 space-y-4">
      {options.length > 0 && (
        <div className="overflow-hidden rounded-2xl border border-slate-800 bg-slate-950/60">
          <div className="border-b border-slate-800 bg-slate-900/70 px-4 py-2.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
            Comparativa estructurada de bancos ({options.length})
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800/80 text-slate-400">
                <tr>
                  <th className="px-4 py-2.5 font-medium">Banco / Producto</th>
                  <th className="px-4 py-2.5 font-medium">Tasa</th>
                  <th scope="col" className="px-4 py-2.5 font-medium">PDF oficial</th>
                  <th scope="col" className="px-4 py-2.5 font-medium">Plazo</th>
                  <th scope="col" className="px-4 py-2.5 font-medium">Monto</th>
                  <th scope="col" className="px-4 py-2.5 font-medium">Requisitos</th>
                  {showWebSource && (
                    <th scope="col" className="px-4 py-2.5 font-medium">Fuente web</th>
                  )}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 text-slate-200">
                {options.map((opt, idx) => (
                  <tr key={`${opt.bank_name}-${idx}`} className="hover:bg-slate-900/50">
                    <td className="px-4 py-3">
                      <div className="font-semibold text-white">
                        {opt.bank_name}
                      </div>
                      <div className="text-[11px] text-slate-400">
                        {opt.product_name}
                      </div>
                    </td>
                    <td className="px-4 py-3 font-medium text-emerald-300">
                      {opt.interest_rate}
                    </td>
                    <td className="px-4 py-3">
                      {opt.tariff_month ? (
                        <div className="whitespace-nowrap text-slate-300">
                          <div>Tarifario {opt.tariff_month} · pág. {opt.source_page}</div>
                          {opt.source_url && (
                            <SourceLink url={opt.source_url} label="Ver origen" />
                          )}
                        </div>
                      ) : isPdfUrl(opt.source_url) ? (
                        <SourceLink url={opt.source_url} label="Ver PDF" />
                      ) : (
                        <span className="text-slate-500">—</span>
                      )}
                    </td>
                    {opt.term || opt.amount || !opt.term_and_amount ? (
                      <>
                        <td className="px-4 py-3 text-slate-300">
                          {opt.term || "No especificado"}
                        </td>
                        <td className="px-4 py-3 text-slate-300">
                          {opt.amount || "No especificado"}
                        </td>
                      </>
                    ) : (
                      <td colSpan={2} className="px-4 py-3 text-slate-300">
                        {opt.term_and_amount}
                      </td>
                    )}
                    <td className="max-w-xs px-4 py-3 text-slate-300">
                      {opt.key_requirements}
                    </td>
                    {showWebSource && (
                      <td className="px-4 py-3">
                        {opt.source_url && !opt.tariff_month && !isPdfUrl(opt.source_url) && (
                          <SourceLink url={opt.source_url} label="Ver fuente" />
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {recommendations.length > 0 && (
        <div className="rounded-xl border border-emerald-500/20 bg-emerald-500/5 p-3.5">
          <div className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold text-emerald-300">
            <Sparkles className="h-3.5 w-3.5" />
            Recomendaciones clave
          </div>
          <ul className="list-disc space-y-1 pl-4 text-xs text-slate-300">
            {recommendations.map((rec, i) => (
              <li key={i}>
                <MarkdownText content={rec} inline />
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
        {evaluation && (
          <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-300">
            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
            Evaluación LangGraph: {(evaluation.score * 100).toFixed(0)}%
          </span>
        )}
        {scrapedPages.map((page) => (
          <a
            key={page.id}
            href={page.url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 rounded-full border border-slate-800 bg-slate-900/70 px-2.5 py-1 text-slate-300 hover:border-slate-600"
          >
            <Globe className="h-3 w-3 text-sky-400" />
            <span className="max-w-[160px] truncate">
              {isPdfUrl(page.url) ? "PDF · " : ""}{page.bank_name || page.url}
            </span>
          </a>
        ))}
      </div>
    </div>
  );
}
