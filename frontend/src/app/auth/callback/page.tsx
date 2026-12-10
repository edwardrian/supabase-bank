"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";
import { getSupabaseBrowserClient } from "@/lib/supabase";

export default function AuthCallbackPage() {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    async function completeSignIn() {
      try {
        const supabase = getSupabaseBrowserClient();
        const params = new URLSearchParams(window.location.search);
        const code = params.get("code");

        if (code) {
          const { error: exchangeError } =
            await supabase.auth.exchangeCodeForSession(code);
          if (exchangeError) {
            setError(exchangeError.message);
            return;
          }
        } else {
          // Para flujos implicit/hash fragment, detectSessionInUrl procesa la sesión
          await supabase.auth.getSession();
        }
        router.replace("/");
      } catch (err) {
        setError(err instanceof Error ? err.message : "Error validando enlace mágico");
      }
    }

    completeSignIn();
  }, [router]);

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#090d16] p-6">
      <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-slate-900/70 p-8 text-center shadow-xl">
        {error ? (
          <>
            <h1 className="text-lg font-semibold text-rose-400">
              No se pudo completar el acceso
            </h1>
            <p className="mt-2 text-sm text-slate-400">{error}</p>
            <button
              onClick={() => router.replace("/")}
              className="mt-6 rounded-lg bg-emerald-500 px-4 py-2 text-sm font-medium text-slate-950 hover:bg-emerald-400"
            >
              Volver al inicio
            </button>
          </>
        ) : (
          <div className="flex flex-col items-center gap-3">
            <Loader2 className="h-7 w-7 animate-spin text-emerald-400" />
            <p className="text-sm text-slate-300">
              Verificando tu Magic Link con Supabase Auth...
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
