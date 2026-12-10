import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "BankRadar AI — Comparador Bancario en Tiempo Real",
  description:
    "Asistente bancario con Crawl4AI, Gemini 3.1 Flash-Lite, LangGraph, LangSmith, Redis y Supabase Realtime",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="es">
      <body className="min-h-screen antialiased selection:bg-emerald-500/30">
        {children}
      </body>
    </html>
  );
}
