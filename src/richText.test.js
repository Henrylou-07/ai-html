import { describe, expect, it } from "vitest";
import {
  compareRichTextContentSignatures,
  compareRichTextSignatures,
  containsRichTextSignature,
} from "./richText";

const signature = {
  text: "Industrial Pump Model CP-750",
  images: [{ src: "/uploads/pump.png", alt: "Pump" }],
  links: [{ href: "https://example.com/spec", text: "Specification" }],
  tables: [[ ["Model", "CP-750"], ["Power", "750 W"] ]],
};

describe("rich-text semantic integrity", () => {
  it("accepts equivalent content signatures", () => {
    expect(compareRichTextSignatures(signature, structuredClone(signature))).toEqual({
      valid: true,
      errors: [],
    });
  });

  it("allows layout-driven text order changes when all visible text is retained", () => {
    const before = { ...signature, text: "Minimum Order Quantity 10 Units Lead Time 15 Days" };
    const reordered = { ...before, text: "Minimum Order Quantity Lead Time 10 Units 15 Days" };
    expect(compareRichTextContentSignatures(before, reordered)).toEqual({ valid: true, errors: [] });
    expect(compareRichTextContentSignatures(before, { ...before, text: "Minimum Order Quantity 10 Units" }).valid).toBe(false);
  });

  it("reports text, image, link and table changes without silently accepting them", () => {
    const changed = {
      ...signature,
      text: "Industrial Pump Model",
      images: [],
      links: [{ href: "https://example.com/other", text: "Specification" }],
      tables: [[ ["Model", "CP-750"] ]],
    };
    const result = compareRichTextSignatures(signature, changed);
    expect(result.valid).toBe(false);
    expect(result.errors).toEqual(expect.arrayContaining([
      expect.stringContaining("文字"),
      expect.stringContaining("图片"),
      expect.stringContaining("链接"),
      expect.stringContaining("表格"),
    ]));
  });

  it("treats image order and table cell order as meaningful", () => {
    const changed = {
      ...signature,
      images: [
        ...signature.images,
        { src: "https://example.com/second.png", alt: "Second" },
      ].reverse(),
      tables: [[ ["Power", "750 W"], ["Model", "CP-750"] ]],
    };
    const result = compareRichTextSignatures(signature, changed);
    expect(result.valid).toBe(false);
    expect(result.errors).toEqual(expect.arrayContaining([
      expect.stringContaining("图片"),
      expect.stringContaining("表格"),
    ]));
  });

  it("allows only explicitly authorized image insertions while preserving source images", () => {
    const before = {
      ...signature,
      images: [
        { src: "/uploads/source-a.png", alt: "A" },
        { src: "/uploads/source-b.png", alt: "B" },
      ],
    };
    const after = {
      ...before,
      images: [
        { src: "/uploads/source-a.png", alt: "A" },
        { src: "/uploads/new.png", alt: "" },
        { src: "/uploads/source-b.png", alt: "B" },
      ],
    };
    expect(compareRichTextContentSignatures(before, after, {
      allowedImageInsertions: [{ src: "/uploads/new.png", alt: "" }],
    })).toEqual({ valid: true, errors: [] });

    expect(compareRichTextContentSignatures(before, {
      ...after,
      images: [{ src: "/uploads/new.png", alt: "" }, { src: "/uploads/source-b.png", alt: "B" }],
    }, {
      allowedImageInsertions: [{ src: "/uploads/new.png", alt: "" }],
    }).errors).toContain("图片数量、顺序、地址或替代文字发生变化。");

    expect(compareRichTextContentSignatures(before, {
      ...after,
      images: [...after.images, { src: "/uploads/extra.png", alt: "" }],
    }, {
      allowedImageInsertions: [{ src: "/uploads/new.png", alt: "" }],
    }).errors).toContain("图片数量、顺序、地址或替代文字发生变化。");
  });

  it("verifies that pasted semantic content survived editor insertion", () => {
    const expected = {
      text: "Pasted content Model A-1",
      images: [{ src: "https://example.com/a.png", alt: "A" }],
      links: [],
      tables: [[ ["Model", "A-1"] ]],
    };
    const intact = containsRichTextSignature(expected, {
      ...expected,
      text: "Existing content Pasted content Model A-1",
      images: [{ src: "old.png", alt: "Old" }, ...expected.images],
    });
    expect(intact.valid).toBe(true);
    const lost = containsRichTextSignature(expected, {
      ...expected,
      text: "Existing content",
      images: [],
      tables: [],
    });
    expect(lost.valid).toBe(false);
    expect(lost.errors.join(" ")).toContain("不完整");
  });
});
