"use client";

import React from "react";

interface Props {
  content: string;
  inline?: boolean;
  className?: string;
}

function isSafeUrl(url: string): boolean {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

/**
 * Renderiza Markdown en línea de forma segura:
 * - [texto](https://...)
 * - **negrita**
 * - *cursiva*
 * - `código`
 * - URLs directas https://...
 */
function renderInline(text: string): React.ReactNode[] {
  const tokenRe =
    /(\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|\*\*([^*]+)\*\*|`([^`]+)`|\*([^*]+)\*|(https?:\/\/[^\s)<>]+))/g;

  const nodes: React.ReactNode[] = [];
  let lastIndex = 0;
  let key = 0;
  let match: RegExpExecArray | null;

  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index));
    }

    const [, , linkLabel, linkHref, boldText, codeText, italicText, bareUrl] = match;

    if (linkLabel && linkHref && isSafeUrl(linkHref)) {
      nodes.push(
        <a
          key={`a-${key++}`}
          href={linkHref}
          target="_blank"
          rel="noreferrer"
          className="font-medium text-sky-400 underline decoration-sky-400/40 underline-offset-2 transition hover:text-sky-300"
        >
          {linkLabel}
        </a>
      );
    } else if (boldText) {
      nodes.push(
        <strong key={`b-${key++}`} className="font-semibold text-white">
          {boldText}
        </strong>
      );
    } else if (codeText) {
      nodes.push(
        <code
          key={`c-${key++}`}
          className="rounded bg-slate-800/90 px-1.5 py-0.5 font-mono text-[0.85em] text-emerald-300"
        >
          {codeText}
        </code>
      );
    } else if (italicText) {
      nodes.push(
        <em key={`i-${key++}`} className="italic text-slate-200">
          {italicText}
        </em>
      );
    } else if (bareUrl && isSafeUrl(bareUrl)) {
      const cleanUrl = bareUrl.replace(/[.,;:!?]+$/, "");
      const trailing = bareUrl.slice(cleanUrl.length);
      nodes.push(
        <a
          key={`u-${key++}`}
          href={cleanUrl}
          target="_blank"
          rel="noreferrer"
          className="break-all font-medium text-sky-400 underline decoration-sky-400/40 underline-offset-2 transition hover:text-sky-300"
        >
          {cleanUrl}
        </a>
      );
      if (trailing) nodes.push(trailing);
    } else {
      nodes.push(match[0]);
    }

    lastIndex = tokenRe.lastIndex;
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex));
  }

  return nodes;
}

export function MarkdownText({ content, inline = false, className = "" }: Props) {
  if (!content) return null;

  if (inline) {
    return <span className={className}>{renderInline(content)}</span>;
  }

  const lines = content.replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let i = 0;
  let blockKey = 0;

  while (i < lines.length) {
    const rawLine = lines[i];
    const trimmed = rawLine.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    // Encabezados (#, ##, ###)
    const headingMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const headingClass =
        level === 1
          ? "text-base font-semibold text-white mt-3 first:mt-0"
          : level === 2
            ? "text-sm font-semibold text-white mt-3 first:mt-0"
            : "text-sm font-medium text-emerald-300 mt-2.5 first:mt-0";
      blocks.push(
        <h3 key={`h-${blockKey++}`} className={headingClass}>
          {renderInline(headingMatch[2])}
        </h3>
      );
      i++;
      continue;
    }

    // Listas con viñetas (- o *)
    if (/^[-*•]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*•]\s+/, ""));
        i++;
      }
      blocks.push(
        <ul
          key={`ul-${blockKey++}`}
          className="list-disc space-y-1.5 pl-5 text-slate-100"
        >
          {items.map((item, idx) => (
            <li key={idx} className="leading-relaxed">
              {renderInline(item)}
            </li>
          ))}
        </ul>
      );
      continue;
    }

    // Listas numeradas (1. ...)
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
        i++;
      }
      blocks.push(
        <ol
          key={`ol-${blockKey++}`}
          className="list-decimal space-y-1.5 pl-5 text-slate-100"
        >
          {items.map((item, idx) => (
            <li key={idx} className="leading-relaxed">
              {renderInline(item)}
            </li>
          ))}
        </ol>
      );
      continue;
    }

    // Párrafo normal (agrupa líneas contiguas que no inicien bloque)
    const paraLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,3})\s+/.test(lines[i].trim()) &&
      !/^[-*•]\s+/.test(lines[i].trim()) &&
      !/^\d+\.\s+/.test(lines[i].trim())
    ) {
      paraLines.push(lines[i].trim());
      i++;
    }
    blocks.push(
      <p key={`p-${blockKey++}`} className="leading-relaxed text-slate-100">
        {renderInline(paraLines.join(" "))}
      </p>
    );
  }

  return <div className={`space-y-2.5 text-sm ${className}`}>{blocks}</div>;
}
