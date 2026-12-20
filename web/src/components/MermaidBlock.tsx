import { useEffect, useId, useRef, useState, type MouseEvent } from "react";
import { createPortal } from "react-dom";

type Props = {
  /** Mermaid source (alias kept for preview / editor call sites). */
  chart?: string;
  code?: string;
};

/** Match agentic-work / GitHub classic — not the vault UI font (IBM Plex). */
const MERMAID_FONT =
  '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';

const SVG_COPY_STYLE_PROPS = [
  "fill",
  "stroke",
  "stroke-width",
  "stroke-dasharray",
  "stroke-opacity",
  "stroke-linecap",
  "stroke-linejoin",
  "fill-opacity",
  "opacity",
  "font-family",
  "font-size",
  "font-weight",
  "font-style",
  "color",
  "stop-color",
  "stop-opacity",
  "marker-end",
  "marker-start",
  "marker-mid",
  "display",
  "visibility",
] as const;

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

function svgExportSize(svg: SVGSVGElement): { width: number; height: number } {
  const vb = svg.viewBox?.baseVal;
  if (vb && vb.width > 0 && vb.height > 0) {
    return { width: Math.ceil(vb.width), height: Math.ceil(vb.height) };
  }
  const box = svg.getBoundingClientRect();
  return {
    width: Math.max(1, Math.ceil(box.width || svg.clientWidth || 1)),
    height: Math.max(1, Math.ceil(box.height || svg.clientHeight || 1)),
  };
}

/** Clone SVG with page CSS baked in — bare SVG as <img> drops CSS variables. */
function cloneSvgForExport(svg: SVGSVGElement): SVGSVGElement {
  const clone = svg.cloneNode(true) as SVGSVGElement;
  clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  clone.setAttribute("xmlns:xlink", "http://www.w3.org/1999/xlink");

  const { width, height } = svgExportSize(svg);
  clone.setAttribute("width", String(width));
  clone.setAttribute("height", String(height));
  if (!clone.getAttribute("viewBox")) {
    clone.setAttribute("viewBox", `0 0 ${width} ${height}`);
  }

  const srcNodes = [svg, ...Array.from(svg.querySelectorAll("*"))];
  const dstNodes = [clone, ...Array.from(clone.querySelectorAll("*"))];
  for (let i = 0; i < srcNodes.length; i += 1) {
    const src = srcNodes[i];
    const dst = dstNodes[i];
    if (!(src instanceof Element) || !(dst instanceof Element)) continue;
    const cs = getComputedStyle(src);
    for (const prop of SVG_COPY_STYLE_PROPS) {
      const value = cs.getPropertyValue(prop).trim();
      if (!value || value === "none" || value === "normal") continue;
      (dst as SVGElement).style.setProperty(prop, value);
    }
  }

  const bg = document.createElementNS("http://www.w3.org/2000/svg", "rect");
  bg.setAttribute("x", "0");
  bg.setAttribute("y", "0");
  bg.setAttribute("width", "100%");
  bg.setAttribute("height", "100%");
  bg.setAttribute("fill", "#ffffff");
  clone.insertBefore(bg, clone.firstChild);
  return clone;
}

/** Rasterize a Mermaid SVG and put a PNG on the clipboard. */
async function copySvgAsPng(svg: SVGSVGElement): Promise<void> {
  if (!navigator.clipboard?.write) {
    throw new Error("Clipboard image write is not available");
  }
  const { width, height } = svgExportSize(svg);
  const clone = cloneSvgForExport(svg);
  const xml = new XMLSerializer().serializeToString(clone);
  const dataUrl = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(xml)}`;
  const image = new Image();
  image.decoding = "sync";
  await new Promise<void>((resolve, reject) => {
    image.onload = () => resolve();
    image.onerror = () => reject(new Error("Failed to load SVG for copy"));
    image.src = dataUrl;
  });

  const scale = Math.min(3, Math.max(2, window.devicePixelRatio || 2));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(width * scale));
  canvas.height = Math.max(1, Math.round(height * scale));
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("canvas");
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  ctx.drawImage(image, 0, 0, width, height);

  const png = await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("png"))), "image/png");
  });
  await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
}

type MenuState = { x: number; y: number };

function MermaidCopyMenu({
  menu,
  onCopy,
  onClose,
}: {
  menu: MenuState;
  onCopy: () => void;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function onOutside(e: Event) {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose();
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    function onScroll() {
      onClose();
    }
    window.addEventListener("pointerdown", onOutside, true);
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("pointerdown", onOutside, true);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [onClose]);

  const pad = 8;
  const approxW = 180;
  const approxH = 48;
  const left = Math.min(menu.x, window.innerWidth - approxW - pad);
  const top = Math.min(menu.y, window.innerHeight - approxH - pad);

  return createPortal(
    <div
      ref={ref}
      className="ctx-menu"
      style={{ left, top }}
      role="menu"
      onContextMenu={(e) => e.preventDefault()}
    >
      <button type="button" className="ctx-item" role="menuitem" onClick={onCopy}>
        Copy image
      </button>
    </div>,
    document.body,
  );
}

/** Render a closed ```mermaid fence as SVG; fall back to source on error. */
export function MermaidBlock({ chart, code }: Props) {
  const reactId = useId().replace(/:/g, "");
  const rootRef = useRef<HTMLDivElement>(null);
  const [svg, setSvg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [menu, setMenu] = useState<MenuState | null>(null);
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

  function onContextMenu(e: MouseEvent<HTMLDivElement>) {
    const diagram = rootRef.current?.querySelector("svg");
    if (!(diagram instanceof SVGSVGElement)) return;
    e.preventDefault();
    e.stopPropagation();
    setMenu({ x: e.clientX, y: e.clientY });
  }

  function handleCopyImage() {
    const diagram = rootRef.current?.querySelector("svg");
    if (!(diagram instanceof SVGSVGElement)) {
      setMenu(null);
      return;
    }
    void copySvgAsPng(diagram)
      .catch((err) => {
        console.error("Copy image failed", err);
        window.alert(
          "이미지 복사에 실패했습니다. 브라우저가 클립보드 이미지 쓰기를 지원하는지 확인해 주세요.",
        );
      })
      .finally(() => setMenu(null));
  }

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
    <>
      <div
        ref={rootRef}
        className="mermaid-block"
        role="img"
        aria-label="Mermaid diagram"
        contentEditable={false}
        onContextMenu={onContextMenu}
        dangerouslySetInnerHTML={{ __html: svg }}
      />
      {menu ? (
        <MermaidCopyMenu
          menu={menu}
          onCopy={handleCopyImage}
          onClose={() => setMenu(null)}
        />
      ) : null}
    </>
  );
}
