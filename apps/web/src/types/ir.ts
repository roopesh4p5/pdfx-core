export type BBox = [number, number, number, number];

export type Editability =
  | "native_editable"
  | "reconstructed_editable"
  | "ocr_editable"
  | "limited"
  | "unsupported";

export interface PageGeometry {
  media_box: BBox;
  crop_box: BBox;
  rotation: 0 | 90 | 180 | 270;
  user_unit: number;
  visual_width: number;
  visual_height: number;
}

export interface TextStyle {
  extracted: {
    font_resource?: string | null;
    font_name?: string | null;
    is_embedded?: boolean | null;
    is_subset?: boolean | null;
    encoding?: string | null;
    font_size?: number | null;
    font_weight: "normal" | "bold" | "unknown";
    italic?: boolean | null;
    fill_color?: string | null;
  };
  inferred: {
    font_family_fallback?: string | null;
    alignment: "left" | "center" | "right" | "justify" | "unknown";
    line_height?: number | null;
  };
}

export interface BoxContainer {
  bbox: BBox;
  original_bbox?: BBox | null;
  fill_color?: string | null;
  stroke_color?: string | null;
  stroke_width: number;
}

export interface TextBlockElement {
  id: string;
  type: "text_block";
  page_id: string;
  source_type: "native_pdf" | "inferred" | "ocr" | "reconstructed";
  editability: Editability;
  editability_reason?: string | null;
  role: "body" | "header" | "footer" | "page_number" | "ocr_region";
  layout_policy: string;
  bbox: BBox;
  content: string;
  style: TextStyle;
  container?: BoxContainer | null;
  confidence: {
    overall: number;
    text: number;
    geometry: number;
    font: number;
    reading_order: number;
  };
  warnings: string[];
}

export interface ImageElement {
  id: string;
  type: "image";
  page_id: string;
  editability: Editability;
  editability_reason?: string | null;
  bbox: BBox;
  width_px?: number | null;
  height_px?: number | null;
  preserve_aspect_ratio?: boolean;
  crop_norm?: [number, number, number, number] | null;
  warnings?: string[];
}

export interface TableCell {
  id: string;
  row_index: number;
  col_index: number;
  bbox: BBox;
  text: string;
  alignment: "left" | "center" | "right";
  fill_color?: string | null;
}

export interface TableElement {
  id: string;
  type: "table";
  page_id: string;
  editability: Editability;
  bbox: BBox;
  row_count: number;
  col_count: number;
  has_header_row: boolean;
  col_widths: number[];
  row_heights: number[];
  cells: TableCell[];
  confidence: {
    overall: number;
  };
  warnings: string[];
}

export interface LinkAnnotationElement {
  id: string;
  type: "link";
  page_id: string;
  editability: Editability;
  editability_reason?: string | null;
  bbox: BBox;
  uri?: string | null;
}

export type AnyPageElement = TextBlockElement | ImageElement | TableElement | LinkAnnotationElement;

export interface PageIR {
  id: string;
  index: number;
  displayed_page_number?: string | null;
  page_class: string;
  ocr_completed: boolean;
  is_generated: boolean;
  is_intentional_blank: boolean;
  geometry: PageGeometry;
  text_blocks: TextBlockElement[];
  images: ImageElement[];
  tables: TableElement[];
  links: LinkAnnotationElement[];
  warnings: string[];
}

export interface DocumentListItem {
  id: string;
  file_name: string;
  file_size_bytes: number;
  page_count: number;
  current_version: number;
  analysis_status: string;
  locked: boolean;
  created_at: string;
  warnings: string[];
  can_undo: boolean;
  can_redo: boolean;
  operations_count: number;
}

export interface EditHistoryEntry {
  operation_id: string;
  version: number;
  page_index: number;
  operation_type: string;
  layout_strategy?: string;
  warnings?: string[];
}

export interface DocumentDetail {
  id: string;
  file_name: string;
  file_size_bytes: number;
  original_sha256: string;
  page_count: number;
  pdf_version?: string | null;
  is_encrypted: boolean;
  locked: boolean;
  has_digital_signatures: boolean;
  has_acroform: boolean;
  page_number_pattern?: string | null;
  current_version: number;
  analysis_status: string;
  warnings: string[];
  can_undo: boolean;
  can_redo: boolean;
  operations: EditHistoryEntry[];
}
