import { useEffect, useId, useState } from "react";

type Props = {
  /** Mermaid source (alias kept for preview / editor call sites). */
  chart?: string;
  code?: string;
};

/** Match agentic-work / GitHub classic — not the vault UI font (IBM Plex). */
const MERMAID_FONT =
  '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';

let mermaidInit: Promise<typeof import("mermaid")> | null = null;

function loadMermaid() {
  if (!mermaidInit) {
    mermaidInit = import("mermaid").then((mod) => {
      const mermaid = mod.default;
      const light =
        document.documentElement.getAttribute("data-theme") === "light";
      mermaid.initialize({
        startOnLoad: false,
        securityLevel: "strict",
        // classic is the pre-v11 default: lavender nodes (GitHub / agentic-work).
        theme: light ? "classic" : "classic-dark",
        fontFamily: MERMAID_FONT,
        themeVariables: {
          fontFamily: MERMAID_FONT,
          fontSize: "14px",
        },
        flowchart: {
          useMaxWidth: false,
          padding: 12,
          nodeSpacing: 36,
          rankSpacing: 36,
        },
        sequence: { useMaxWidth: false },
        class: { useMaxWidth: false },
        state: { useMaxWidth: false },
        er: { useMaxWidth: false },
        gantt: { useMaxWidth: false },
        pie: { useMaxWidth: false },
        journey: { useMaxWidth: false },
        timeline: { useMaxWidth: false },
        gitGraph: { useMaxWidth: false },
        mindmap: { useMaxWidth: false },
        quadrantChart: { useMaxWidth: false },
        xyChart: { useMaxWidth: false },
        block: { useMaxWidth: false },
        architecture: { useMaxWidth: false },
      });
      return mod;
    });
  }
  return mermaidInit;
}

/** Prefer viewBox pixel size so CSS can size without stretching to 100%. */
function normalizeMermaidSvg(raw: string): string {
  const doc = new DOMParser().parseFromString(raw, "image/svg+xml");
  const el = doc.documentElement;
  if (!el || el.querySelector("parsererror")) return raw;

  const vb = el.getAttribute("viewBox")?.trim().split(/[\s,]+/).map(Number);
  if (vb && vb.length === 4 && vb[2]! > 0 && vb[3]! > 0) {
    el.setAttribute("width", String(Math.ceil(vb[2]!)));
    el.setAttribute("height", String(Math.ceil(vb[3]!)));
  } else {
    const w = el.getAttribute("width");
    if (w === "100%" || w?.endsWith("%")) el.removeAttribute("width");
  }
  el.style.removeProperty("max-width");
  el.style.removeProperty("width");
  el.style.removeProperty("height");
  return new XMLSerializer().serializeToString(el);
}

/** Render a closed ```mermaid fence as SVG; fall back to source on error. */
export function MermaidBlock({ chart, code }: Props) {
  const reactId = useId().replace(/:/g, "");
  const [svg, setSvg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const source = (code ?? chart ?? "").trim();

  useEffect(() => {
    let cancelled = false;
    if (!source) {
      setSvg(null);
      setError(null);
      return;
    }

    (async () => {
      try {
        const mod = await loadMermaid();
        const id = `mermaid-${reactId}-${Math.random().toString(36).slice(2, 9)}`;
        const { svg: rendered } = await mod.default.render(id, source);
        if (!cancelled) {
          setSvg(normalizeMermaidSvg(rendered));
          setError(null);
        }
      } catch (err) {
        if (!cancelled) {
          setSvg(null);
          setError(err instanceof Error ? err.message : "Mermaid render failed");
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [source, reactId]);

  if (error) {
    return (
      <div className="mermaid-block mermaid-error" role="alert">
        <p className="mermaid-error-msg">Mermaid 렌더 실패: {error}</p>
        <pre>
          <code>{source}</code>
        </pre>
      </div>
    );
  }

  if (!svg) {
    return (
      <div className="mermaid-block mermaid-loading" aria-busy="true">
        다이어그램 렌더링 중…
      </div>
    );
  }

  return (
    <div
      className="mermaid-block"
      role="img"
      aria-label="Mermaid diagram"
      dangerouslySetInnerHTML={{ __html: svg }}
    />
  );
}
