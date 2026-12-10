"use client";

import { useState } from "react";
import type { EmailOtpType } from "@supabase/supabase-js";
import { Landmark, Mail, Loader2, ShieldCheck } from "lucide-react";
import { requestInstantLogin } from "@/lib/api";
import { getSupabaseBrowserClient } from "@/lib/supabase";

export function MagicLinkLogin() {
  const [email, setEmail] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const normalized = email.trim().toLowerCase();
    if (!normalized) return;

    setLoading(true);
    setError(null);
    try {
      const supabase = getSupabaseBrowserClient();
      const { token_hash, verification_type } = await requestInstantLogin(normalized);
      const otpType = (
        verification_type === "signup" ||
        verification_type === "magiclink" ||
        verification_type === "email"
          ? verification_type
          : "magiclink"
      ) as EmailOtpType;

      const { error: authError } = await supabase.auth.verifyOtp({
        token_hash,
        type: otpType,
      });

      if (authError) {
        setError(authError.message);
      }
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Error iniciando sesión con tu correo"
      );
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-gradient-to-br from-[#090d16] via-[#0d1424] to-[#090d16] p-6">
      <div className="w-full max-w-md rounded-3xl border border-slate-800/80 bg-slate-900/70 p-8 shadow-2xl backdrop-blur">
        <div className="mb-6 flex items-center gap-3">
          <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-emerald-500/15 text-emerald-400 ring-1 ring-emerald-500/30">
            <Landmark className="h-6 w-6" />
          </div>
          <div>
            <h1 className="text-xl font-semibold text-white">BankRadar AI</h1>
            <p className="text-xs text-slate-400">
              Crawl4AI · Gemini 3.1 Flash-Lite · LangGraph · Realtime
            </p>
          </div>
        </div>

        <p className="mb-6 text-sm leading-relaxed text-slate-300">
          Compara créditos, tasas y requisitos directamente desde páginas de
          bancos en tiempo real. Ingresa cualquier correo para acceder al
          instante y guardar tu historial y memoria de conversación.
        </p>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label
              htmlFor="email"
              className="mb-1.5 block text-xs font-medium uppercase tracking-wider text-slate-400"
            >
              Correo electrónico
            </label>
            <div className="relative">
              <Mail className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
              <input
                id="email"
                type="email"
                required
                autoComplete="email"
                placeholder="tu@correo.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="w-full rounded-xl border border-slate-700/80 bg-slate-950/70 py-3 pl-10 pr-4 text-sm text-white placeholder-slate-500 outline-none transition focus:border-emerald-500 focus:ring-2 focus:ring-emerald-500/20"
              />
            </div>
          </div>

          {error && (
            <p className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
              {error}
            </p>
          )}

          <button
            type="submit"
            disabled={loading}
            className="flex w-full items-center justify-center gap-2 rounded-xl bg-emerald-500 px-4 py-3 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {loading ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                Ingresando...
              </>
            ) : (
              "Ingresar ahora"
            )}
          </button>
        </form>

        <div className="mt-6 flex items-start gap-2 border-t border-slate-800/80 pt-4 text-xs text-slate-500">
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />
          <span>
            Acceso inmediato con sesión de Supabase Auth + RLS. Tu historial y
            memoria en Redis quedan asociados a tu correo.
          </span>
        </div>
      </div>
    </div>
  );
}
