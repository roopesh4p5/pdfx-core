import { describe, expect, it } from "vitest";
import { estimatePreviewBboxes, irBboxToViewportRect, viewportPointToIr } from "../utils/geometry";
import type { TextBlockElement } from "../types/ir";

describe("geometry transforms", () => {
  it("scales IR bbox cleanly to viewport and converts pointer back", () => {
    const rect = irBboxToViewportRect([72, 100, 272, 124], 1.5);
    expect(rect).toEqual({
      left: 108,
      top: 150,
      width: 300,
      height: 36,
    });
    const [ix, iy] = viewportPointToIr(108, 150, 1.5);
    expect(ix).toBe(72);
    expect(iy).toBe(100);
  });

  it("grows enclosing container bbox live when draft text expands", () => {
    const block: TextBlockElement = {
      id: "b1",
      type: "text_block",
      page_id: "p0",
      source_type: "native_pdf",
      editability: "native_editable",
      role: "body",
      layout_policy: "flow",
      bbox: [62, 43, 140, 53],
      content: "Test laboratory",
      style: {
        extracted: { font_size: 10, font_weight: "bold", italic: false, fill_color: "#112233" },
        inferred: { alignment: "left", line_height: 12.5 },
      },
      container: {
        bbox: [54, 32, 220, 62],
        original_bbox: [54, 32, 220, 62],
        fill_color: "#f2f5f7",
        stroke_color: "#cbd5e1",
        stroke_width: 1,
      },
      confidence: { overall: 1, text: 1, geometry: 1, font: 1, reading_order: 1 },
      warnings: [],
    };

    const grown = estimatePreviewBboxes(
      block,
      {
        elementId: "b1",
        text: "Test laboratory extended title that wraps across multiple lines inside this shaded banner",
        fontSize: 10,
        fontWeight: "bold",
      },
      595,
    );
    expect(grown.changed).toBe(true);
    expect(grown.textBbox[3]).toBeGreaterThan(block.bbox[3]);
    expect(grown.containerBbox).not.toBeNull();
    expect(grown.containerBbox![3]).toBeGreaterThan(block.container!.bbox[3]);
  });
});
