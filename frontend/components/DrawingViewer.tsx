"use client";

import { useEffect, useRef, useState } from "react";
import type OpenSeadragon from "openseadragon";
import type { BBox, SheetInfo } from "@/lib/api";

export interface Overlay {
  id: string;
  bbox: BBox; // sheet units
  kind: string; // css modifier: title, bom, dimension, hole, added, removed, ...
  label?: string;
}

interface Props {
  sheet: SheetInfo;
  overlays: Overlay[];
  selected?: string | null;
  onSelect?: (id: string) => void;
  focus?: BBox | null;
  onReady?: (viewer: OpenSeadragon.Viewer | null) => void;
}

export default function DrawingViewer({ sheet, overlays, selected, onSelect, focus, onReady }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<OpenSeadragon.Viewer | null>(null);
  const osdRef = useRef<typeof OpenSeadragon | null>(null);
  const [ready, setReady] = useState(false);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;

  // create the viewer once per sheet
  useEffect(() => {
    let cancelled = false;
    setReady(false);
    (async () => {
      const OSD = (await import("openseadragon")).default;
      if (cancelled || !host.current) return;
      osdRef.current = OSD;
      const v = OSD({
        element: host.current,
        tileSources: sheet.dzi_url,
        showNavigationControl: false,
        showNavigator: true,
        navigatorPosition: "BOTTOM_RIGHT",
        maxZoomPixelRatio: 4,
        visibilityRatio: 0.5,
        gestureSettingsMouse: { clickToZoom: false, dblClickToZoom: true },
        crossOriginPolicy: false,
      });
      v.addOnceHandler("open", () => {
        if (!cancelled) setReady(true);
      });
      viewerRef.current = v;
      onReady?.(v);
    })();
    return () => {
      cancelled = true;
      onReady?.(null);
      viewerRef.current?.destroy();
      viewerRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sheet.dzi_url]);

  // draw overlays
  useEffect(() => {
    const v = viewerRef.current;
    const OSD = osdRef.current;
    if (!ready || !v || !OSD) return;
    v.clearOverlays();
    const s = sheet.render_scale;
    const trackers: OpenSeadragon.MouseTracker[] = [];
    for (const o of overlays) {
      const [x0, y0, x1, y1] = o.bbox;
      const el = document.createElement("div");
      el.className = `ov ov-${o.kind}${o.id === selected ? " ov-selected" : ""}`;
      el.title = o.label ?? "";
      if (o.label && o.id === selected) {
        const tag = document.createElement("span");
        tag.className = "ov-label";
        tag.textContent = o.label;
        el.appendChild(tag);
      }
      const rect = v.viewport.imageToViewportRectangle(x0 * s, y0 * s, Math.max(x1 - x0, 1) * s, Math.max(y1 - y0, 1) * s);
      v.addOverlay({ element: el, location: rect });
      trackers.push(
        new OSD.MouseTracker({
          element: el,
          clickHandler: () => onSelectRef.current?.(o.id),
        }),
      );
    }
    return () => trackers.forEach((t) => t.destroy());
  }, [ready, overlays, selected, sheet.render_scale]);

  // pan to a box
  useEffect(() => {
    const v = viewerRef.current;
    if (!ready || !v || !focus) return;
    const s = sheet.render_scale;
    const [x0, y0, x1, y1] = focus;
    const pad = Math.max(x1 - x0, y1 - y0) * 1.5 + 20 / sheet.mm_per_unit;
    const rect = v.viewport.imageToViewportRectangle((x0 - pad) * s, (y0 - pad) * s, (x1 - x0 + 2 * pad) * s, (y1 - y0 + 2 * pad) * s);
    v.viewport.fitBounds(rect);
  }, [ready, focus, sheet.render_scale, sheet.mm_per_unit]);

  const zoom = (f: number) => {
    const v = viewerRef.current;
    if (v) v.viewport.zoomBy(f);
  };

  return (
    <div className="viewer-wrap">
      <div ref={host} className="viewer" />
      <div className="viewer-tools">
        <button onClick={() => zoom(1.5)} aria-label="Zoom in">+</button>
        <button onClick={() => zoom(1 / 1.5)} aria-label="Zoom out">−</button>
        <button onClick={() => viewerRef.current?.viewport.goHome()} aria-label="Fit">⤢</button>
      </div>
      {!ready && <div className="viewer-loading">Loading drawing…</div>}
    </div>
  );
}
