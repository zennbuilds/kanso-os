//! Live Text recognition model: structured OCR output in image coordinates.
//!
//! Tesseract TSV words are grouped into lines, lines are clustered into
//! columns (so drag-selection and Copy All follow reading order down a
//! column instead of jumping across gutters), and the result supports
//! word/line/span selection. Privacy filtering masks words covered by
//! redaction annotations or outside the crop, so redacted text can never
//! be selected or copied. All geometry is image pixels; the editor maps
//! through `CanvasTransform` for rendering and hit-testing.

use crate::state::screenshot::{PixelRect, Rect};

/// One recognized word with its bounding box in original image pixels.
#[derive(Debug, Clone, PartialEq)]
pub struct OcrWord {
    pub text: String,
    pub rect: PixelRect,
    pub conf: f64,
}

/// One line of words in reading order, assigned to a column.
#[derive(Debug, Clone, PartialEq)]
pub struct OcrLine {
    pub words: Vec<OcrWord>,
    pub rect: PixelRect,
    pub column: usize,
}

impl OcrLine {
    pub fn text(&self) -> String {
        self.words
            .iter()
            .map(|w| w.text.as_str())
            .collect::<Vec<_>>()
            .join(" ")
    }

}

/// A full OCR result over one base image, lines in reading order.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct TextDocument {
    pub lines: Vec<OcrLine>,
    pub image_w: i32,
    pub image_h: i32,
}

impl TextDocument {
    pub fn new(image_w: i32, image_h: i32) -> Self {
        Self {
            lines: Vec::new(),
            image_w,
            image_h,
        }
    }

    pub fn is_empty(&self) -> bool {
        self.lines.iter().all(|l| l.words.is_empty())
    }

    pub fn word_count(&self) -> usize {
        self.lines.iter().map(|l| l.words.len()).sum()
    }

    /// Whole-document text in reading order (already privacy-filtered when
    /// this document came from [`Self::filtered`]).
    pub fn full_text(&self) -> String {
        self.lines
            .iter()
            .filter_map(|line| {
                let text = line.text();
                (!text.is_empty()).then_some(text)
            })
            .collect::<Vec<_>>()
            .join("\n")
    }

    /// Word whose rect (expanded by `slack` image px) contains `point`.
    pub fn word_at(&self, point: (f64, f64), slack: f64) -> Option<(usize, usize)> {
        for (line_idx, line) in self.lines.iter().enumerate() {
            for (word_idx, word) in line.words.iter().enumerate() {
                let r = word.rect;
                if point.0 >= f64::from(r.x) - slack
                    && point.0 <= f64::from(r.x + r.w) + slack
                    && point.1 >= f64::from(r.y) - slack
                    && point.1 <= f64::from(r.y + r.h) + slack
                {
                    return Some((line_idx, word_idx));
                }
            }
        }
        None
    }

    /// Nearest word to `point` (for drag-selection endpoints): pick the
    /// line whose vertical band is closest, then the word closest in x.
    pub fn nearest_word(&self, point: (f64, f64)) -> Option<(usize, usize)> {
        let mut best: Option<(usize, usize, f64)> = None;
        for (line_idx, line) in self.lines.iter().enumerate() {
            let dy = vertical_distance(point.1, line.rect);
            for (word_idx, word) in line.words.iter().enumerate() {
                let dx = horizontal_distance(point.0, word.rect);
                let dist = dy.hypot(dx);
                if best.is_none_or(|(_, _, best_dist)| dist < best_dist) {
                    best = Some((line_idx, word_idx, dist));
                }
            }
        }
        best.map(|(l, w, _)| (l, w))
    }

    /// Line index whose rect (expanded by `slack`) contains `point`.
    pub fn line_at(&self, point: (f64, f64), slack: f64) -> Option<usize> {
        self.lines.iter().position(|line| {
            let r = line.rect;
            point.0 >= f64::from(r.x) - slack
                && point.0 <= f64::from(r.x + r.w) + slack
                && point.1 >= f64::from(r.y) - slack
                && point.1 <= f64::from(r.y + r.h) + slack
        })
    }

    fn normalize_span(
        &self,
        start: (usize, usize),
        end: (usize, usize),
    ) -> Option<((usize, usize), (usize, usize))> {
        if start.0 >= self.lines.len() || end.0 >= self.lines.len() {
            return None;
        }
        if start.1 >= self.lines[start.0].words.len()
            || end.1 >= self.lines[end.0].words.len()
        {
            return None;
        }
        Some(if start <= end {
            (start, end)
        } else {
            (end, start)
        })
    }

    /// Words covered by a span, in reading order. The span never crosses a
    /// column gutter: if the endpoint is in another column, the span ends
    /// at the last word of the start column.
    pub fn span_words(
        &self,
        start: (usize, usize),
        end: (usize, usize),
    ) -> Vec<(usize, usize)> {
        let Some((start, end)) = self.normalize_span(start, end) else {
            return Vec::new();
        };
        let column = self.lines[start.0].column;
        let mut words = Vec::new();
        let mut line_idx = start.0;
        loop {
            let line = &self.lines[line_idx];
            let from = if line_idx == start.0 { start.1 } else { 0 };
            let to = if line_idx == end.0 && line.column == column {
                end.1
            } else {
                line.words.len().saturating_sub(1)
            };
            for word_idx in from..=to.min(line.words.len().saturating_sub(1)) {
                words.push((line_idx, word_idx));
            }
            if line_idx == end.0 || line_idx + 1 >= self.lines.len() {
                break;
            }
            if self.lines[line_idx + 1].column != column {
                break;
            }
            line_idx += 1;
        }
        words
    }

    /// Selected span as plain text (words joined by spaces, lines by `\n`).
    pub fn span_text(&self, start: (usize, usize), end: (usize, usize)) -> Option<String> {
        let words = self.span_words(start, end);
        if words.is_empty() {
            return None;
        }
        let mut parts: Vec<String> = Vec::new();
        let mut current_line = usize::MAX;
        let mut current = String::new();
        for (line_idx, word_idx) in words {
            if line_idx != current_line {
                if !current.is_empty() {
                    parts.push(std::mem::take(&mut current));
                }
                current_line = line_idx;
            }
            if !current.is_empty() {
                current.push(' ');
            }
            current.push_str(&self.lines[line_idx].words[word_idx].text);
        }
        if !current.is_empty() {
            parts.push(current);
        }
        let text = parts.join("\n");
        (!text.is_empty()).then_some(text)
    }

    /// Word rects covered by a span (for highlight rendering).
    pub fn span_rects(
        &self,
        start: (usize, usize),
        end: (usize, usize),
    ) -> Vec<PixelRect> {
        self.span_words(start, end)
            .iter()
            .map(|&(l, w)| self.lines[l].words[w].rect)
            .collect()
    }

    /// Privacy-filtered view: drop words outside `crop` (by center) and
    /// words covered by any redaction rect (center inside, or >50% of the
    /// word area overlapped). Line rects are recomputed; empty lines and
    /// their columns are dropped and columns renumbered in order.
    pub fn filtered(&self, redactions: &[Rect], crop: PixelRect) -> TextDocument {
        let mut lines: Vec<OcrLine> = Vec::new();
        let mut column_map: Vec<usize> = Vec::new();
        for line in &self.lines {
            let words: Vec<OcrWord> = line
                .words
                .iter()
                .filter(|word| {
                    let center = (
                        f64::from(word.rect.x) + f64::from(word.rect.w) / 2.0,
                        f64::from(word.rect.y) + f64::from(word.rect.h) / 2.0,
                    );
                    crop.contains(center.0 as i32, center.1 as i32)
                        && !redactions.iter().any(|redact| {
                            redact.contains(center.0, center.1)
                                || overlap_fraction(word.rect, *redact) > 0.5
                        })
                })
                .cloned()
                .collect();
            if words.is_empty() {
                continue;
            }
            let rect = union_words(&words);
            let column = match column_map.iter().position(|old| *old == line.column) {
                Some(new) => new,
                None => {
                    column_map.push(line.column);
                    column_map.len() - 1
                }
            };
            lines.push(OcrLine {
                words,
                rect,
                column,
            });
        }
        TextDocument {
            lines,
            image_w: self.image_w,
            image_h: self.image_h,
        }
    }
}

fn vertical_distance(y: f64, rect: PixelRect) -> f64 {
    if y < f64::from(rect.y) {
        f64::from(rect.y) - y
    } else if y > f64::from(rect.y + rect.h) {
        y - f64::from(rect.y + rect.h)
    } else {
        0.0
    }
}

fn horizontal_distance(x: f64, rect: PixelRect) -> f64 {
    if x < f64::from(rect.x) {
        f64::from(rect.x) - x
    } else if x > f64::from(rect.x + rect.w) {
        x - f64::from(rect.x + rect.w)
    } else {
        0.0
    }
}

/// Fraction of `word` covered by `redact`.
fn overlap_fraction(word: PixelRect, redact: Rect) -> f64 {
    let area = f64::from(word.w.max(0)) * f64::from(word.h.max(0));
    if area <= 0.0 {
        return 0.0;
    }
    let x0 = f64::from(word.x).max(redact.x);
    let y0 = f64::from(word.y).max(redact.y);
    let x1 = f64::from(word.x + word.w).min(redact.right());
    let y1 = f64::from(word.y + word.h).min(redact.bottom());
    if x1 <= x0 || y1 <= y0 {
        return 0.0;
    }
    ((x1 - x0) * (y1 - y0)) / area
}

fn union_words(words: &[OcrWord]) -> PixelRect {
    let mut x0 = i32::MAX;
    let mut y0 = i32::MAX;
    let mut x1 = i32::MIN;
    let mut y1 = i32::MIN;
    for word in words {
        x0 = x0.min(word.rect.x);
        y0 = y0.min(word.rect.y);
        x1 = x1.max(word.rect.x + word.rect.w);
        y1 = y1.max(word.rect.y + word.rect.h);
    }
    PixelRect::new(x0, y0, (x1 - x0).max(0), (y1 - y0).max(0))
}

// ---------------------------------------------------------------------------
// Grouping: raw TSV words -> lines -> columns (reading order)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
struct RawWord {
    key: (i64, i64, i64),
    word: OcrWord,
}

/// Group words into lines by their TSV (block, paragraph, line) identity,
/// cluster lines into columns, and order lines for reading: columns left
/// to right, lines top to bottom within a column.
pub fn group_words(mut words: Vec<OcrWord>, keys: &[(i64, i64, i64)], image_w: i32) -> Vec<OcrLine> {
    if words.is_empty() {
        return Vec::new();
    }
    debug_assert_eq!(words.len(), keys.len());
    let mut raw: Vec<RawWord> = words
        .drain(..)
        .zip(keys.iter().copied())
        .map(|(word, key)| RawWord { key, word })
        .collect();
    // Sort by (block, paragraph+line, word); group by the first two.
    raw.sort_by_key(|r| r.key);

    let mut lines: Vec<OcrLine> = Vec::new();
    let mut current_key: Option<(i64, i64)> = None;
    for entry in raw {
        let group_key = (entry.key.0, entry.key.1);
        if current_key == Some(group_key) {
            if let Some(line) = lines.last_mut() {
                line.words.push(entry.word);
                continue;
            }
        }
        current_key = Some(group_key);
        let rect = entry.word.rect;
        lines.push(OcrLine {
            words: vec![entry.word],
            rect,
            column: 0,
        });
    }
    // Recompute line rects after grouping; order words left-to-right.
    for line in lines.iter_mut() {
        line.words.sort_by_key(|w| w.rect.x);
        line.rect = union_words(&line.words);
    }
    // Tesseract often puts both columns of a row under one TSV line id;
    // split lines at large horizontal gutters so columns stay separate.
    let lines = split_lines_at_gutters(lines);
    let mut lines = lines;
    assign_columns(&mut lines, image_w);
    lines
}

/// Split a line at horizontal word gaps wider than ~1.8x the line height
/// (column gutters), preserving word order.
fn split_lines_at_gutters(lines: Vec<OcrLine>) -> Vec<OcrLine> {
    let mut out: Vec<OcrLine> = Vec::new();
    for line in lines {
        if line.words.len() < 2 {
            out.push(line);
            continue;
        }
        let mut heights: Vec<i32> = line.words.iter().map(|w| w.rect.h).collect();
        heights.sort_unstable();
        let median_h = f64::from(heights[heights.len() / 2].max(1));
        let threshold = (1.8 * median_h).max(28.0);
        let mut current: Vec<OcrWord> = Vec::new();
        let flush = |current: &mut Vec<OcrWord>, out: &mut Vec<OcrLine>| {
            if current.is_empty() {
                return;
            }
            let words = std::mem::take(current);
            out.push(OcrLine {
                rect: union_words(&words),
                words,
                column: 0,
            });
        };
        for word in line.words {
            let gap = match current.last() {
                Some(prev) => f64::from(word.rect.x - (prev.rect.x + prev.rect.w)),
                None => 0.0,
            };
            if gap > threshold {
                flush(&mut current, &mut out);
            }
            current.push(word);
        }
        flush(&mut current, &mut out);
    }
    out
}

/// Column assignment: cluster lines whose x-ranges overlap substantially
/// (or whose left edges align), treating full-width lines as belonging to
/// the column whose left edge they share. Columns are ordered by their
/// leftmost line; lines within a column by (y, x).
fn assign_columns(lines: &mut [OcrLine], image_w: i32) {
    let n = lines.len();
    let wide_threshold = (f64::from(image_w.max(1)) * 0.75).max(1.0);
    let mut parent: Vec<usize> = (0..n).collect();
    fn find(parent: &mut [usize], mut i: usize) -> usize {
        while parent[i] != i {
            let next = parent[i];
            parent[i] = parent[next];
            i = next;
        }
        i
    }
    for i in 0..n {
        for j in (i + 1)..n {
            let (a, b) = (&lines[i].rect, &lines[j].rect);
            if f64::from(a.w) > wide_threshold || f64::from(b.w) > wide_threshold {
                continue;
            }
            let overlap = f64::from((a.x + a.w).min(b.x + b.w) - a.x.max(b.x)).max(0.0);
            let narrower = f64::from(a.w.min(b.w)).max(1.0);
            let aligned = (a.x - b.x).abs() <= 48;
            if overlap > 0.4 * narrower || aligned {
                let (ra, rb) = (find(&mut parent, i), find(&mut parent, j));
                if ra != rb {
                    parent[rb] = ra;
                }
            }
        }
    }
    // Cluster index per line.
    let root_of = |parent: &Vec<usize>, i: usize| {
        let mut root = i;
        while parent[root] != root {
            root = parent[root];
        }
        root
    };
    let mut clusters: Vec<Vec<usize>> = Vec::new();
    for i in 0..n {
        if f64::from(lines[i].rect.w) > wide_threshold {
            continue;
        }
        let root = root_of(&parent, i);
        match clusters.iter_mut().find(|c| c.first().is_some_and(|&first| root_of(&parent, first) == root)) {
            Some(cluster) => cluster.push(i),
            None => clusters.push(vec![i]),
        }
    }
    clusters.sort_by_key(|cluster| {
        cluster
            .iter()
            .map(|&i| lines[i].rect.x)
            .min()
            .unwrap_or(0)
    });
    // Assign wide lines to the cluster sharing their left edge (or column 0).
    let mut widelines: Vec<usize> = Vec::new();
    for (column, cluster) in clusters.iter().enumerate() {
        for &i in cluster {
            lines[i].column = column;
        }
    }
    for i in 0..n {
        if f64::from(lines[i].rect.w) > wide_threshold {
            widelines.push(i);
        }
    }
    if clusters.is_empty() {
        for line in lines.iter_mut() {
            line.column = 0;
        }
    } else {
        for i in widelines {
            let x0 = lines[i].rect.x;
            let mut best = 0usize;
            let mut best_dist = i32::MAX;
            for (column, cluster) in clusters.iter().enumerate() {
                let cluster_x = cluster
                    .iter()
                    .map(|&j| lines[j].rect.x)
                    .min()
                    .unwrap_or(0);
                let dist = (cluster_x - x0).abs();
                if dist < best_dist {
                    best_dist = dist;
                    best = column;
                }
            }
            lines[i].column = best;
        }
    }
    // Reading order: column, then y, then x. Stable sort keeps TSV order
    // for exact ties.
    lines.sort_by(|a, b| {
        a.column
            .cmp(&b.column)
            .then(a.rect.y.cmp(&b.rect.y))
            .then(a.rect.x.cmp(&b.rect.x))
    });
    // Renumber columns densely in case a cluster vanished.
    let mut remap: Vec<usize> = Vec::new();
    for line in lines.iter_mut() {
        let mapped = match remap.iter().position(|old| *old == line.column) {
            Some(pos) => pos,
            None => {
                remap.push(line.column);
                remap.len() - 1
            }
        };
        line.column = mapped;
    }
}

// ---------------------------------------------------------------------------
// Tesseract TSV parsing + preprocessing plan
// ---------------------------------------------------------------------------

/// How the source image was transformed before OCR; used to map TSV boxes
/// back to original image pixels.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PreprocessPlan {
    pub scale: f64,
    pub pad: i32,
    pub invert: bool,
}

/// Polarity from border luminance (dark terminal/theme -> invert to
/// black-on-white for tesseract); 2x upscale for small captures where
/// glyphs would otherwise be under the LSTM's comfortable size; 16px pad.
pub fn plan_for(image_w: i32, image_h: i32, border_mean_luma: f64) -> PreprocessPlan {
    // Cap OCR input at ~1.4 MP: full-screen dense captures otherwise push
    // tesseract past a second in the VM; box back-mapping stays exact.
    let pixels = f64::from(image_w.max(1)) * f64::from(image_h.max(1));
    let scale = if image_h > 0 && image_h < 450 {
        2.0
    } else if pixels > 1_400_000.0 {
        (1_400_000.0 / pixels).sqrt()
    } else {
        1.0
    };
    PreprocessPlan {
        scale,
        pad: 16,
        invert: border_mean_luma < 128.0,
    }
}

/// Parse `tesseract … tsv` output into words mapped back to original image
/// coordinates. `min_conf` drops low-confidence words (default 30).
pub fn parse_tsv(
    tsv: &str,
    plan: &PreprocessPlan,
    image_w: i32,
    image_h: i32,
    min_conf: f64,
) -> (Vec<OcrWord>, Vec<(i64, i64, i64)>) {
    let mut lines_iter = tsv.lines();
    let header = match lines_iter.next() {
        Some(h) => h.split('\t').map(str::to_string).collect::<Vec<_>>(),
        None => return (Vec::new(), Vec::new()),
    };
    let col = |name: &str| header.iter().position(|h| h == name);
    let (Some(i_level), Some(i_left), Some(i_top), Some(i_w), Some(i_h), Some(i_conf), Some(i_text)) =
        (
            col("level"),
            col("left"),
            col("top"),
            col("width"),
            col("height"),
            col("conf"),
            col("text"),
        )
    else {
        return (Vec::new(), Vec::new());
    };
    let i_block = col("block_num");
    let i_par = col("par_num").or_else(|| col("paragraph_num"));
    let i_line = col("line_num");
    let i_word = col("word_num");
    let num = |fields: &[&str], idx: Option<usize>| -> i64 {
        idx.and_then(|i| fields.get(i))
            .and_then(|v| v.parse::<i64>().ok())
            .unwrap_or(0)
    };
    let bounds = PixelRect::new(0, 0, image_w, image_h);
    let mut words = Vec::new();
    let mut keys = Vec::new();
    for line in lines_iter {
        if line.is_empty() {
            continue;
        }
        let fields: Vec<&str> = line.split('\t').collect();
        if fields.get(i_level) != Some(&"5") {
            continue;
        }
        let text = fields.get(i_text).copied().unwrap_or("").trim();
        if text.is_empty() {
            continue;
        }
        let conf: f64 = fields
            .get(i_conf)
            .and_then(|v| v.parse::<f64>().ok())
            .unwrap_or(-1.0);
        if conf < min_conf {
            continue;
        }
        let parse_i = |idx: usize| fields.get(idx).and_then(|v| v.parse::<i32>().ok()).unwrap_or(0);
        let (left, top, width, height) = (
            parse_i(i_left),
            parse_i(i_top),
            parse_i(i_w),
            parse_i(i_h),
        );
        let inv = |v: i32| ((f64::from(v - plan.pad)) / plan.scale).round() as i32;
        let rect = PixelRect::new(
            inv(left),
            inv(top),
            (f64::from(width) / plan.scale).round() as i32,
            (f64::from(height) / plan.scale).round() as i32,
        )
        .intersect(&bounds);
        if rect.is_degenerate() {
            continue;
        }
        keys.push((
            num(&fields, i_block),
            num(&fields, i_par) * 1000 + num(&fields, i_line),
            num(&fields, i_word),
        ));
        words.push(OcrWord {
            text: text.to_string(),
            rect,
            conf,
        });
    }
    (words, keys)
}

/// Full pipeline from TSV text to an ordered document.
pub fn document_from_tsv(
    tsv: &str,
    plan: &PreprocessPlan,
    image_w: i32,
    image_h: i32,
) -> TextDocument {
    let (words, keys) = parse_tsv(tsv, plan, image_w, image_h, 30.0);
    TextDocument {
        lines: group_words(words, &keys, image_w),
        image_w,
        image_h,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn word(text: &str, x: i32, y: i32, w: i32, h: i32) -> OcrWord {
        OcrWord {
            text: text.to_string(),
            rect: PixelRect::new(x, y, w, h),
            conf: 90.0,
        }
    }

    fn two_column_doc() -> TextDocument {
        // Interleaved TSV order (line-by-line across the gutter).
        let words = vec![
            word("Left", 10, 10, 40, 20),
            word("Right", 400, 10, 45, 20),
            word("one", 55, 10, 30, 20),
            word("zwei", 450, 10, 40, 20),
            word("two", 10, 40, 30, 20),
            word("drei", 400, 40, 40, 20),
        ];
        // (block, par*1000+line, word): Left+one share a line, two is the
        // next left line; Right+zwei share a line, drei is the next right line.
        let keys = vec![
            (1, 1001, 1),
            (2, 1001, 1),
            (1, 1001, 2),
            (2, 1001, 2),
            (1, 1002, 1),
            (2, 1002, 1),
        ];
        TextDocument {
            lines: group_words(words, &keys, 600),
            image_w: 600,
            image_h: 200,
        }
    }

    #[test]
    fn grouping_orders_columns_left_then_right() {
        let doc = two_column_doc();
        let texts: Vec<String> = doc.lines.iter().map(|l| l.text()).collect();
        assert_eq!(
            texts,
            vec!["Left one", "two", "Right zwei", "drei"],
            "reading order must finish column 1 before column 2"
        );
        assert_eq!(doc.full_text(), "Left one\ntwo\nRight zwei\ndrei");
    }

    #[test]
    fn gutter_split_separates_tsv_line_spanning_columns() {
        // One TSV line id covering both columns (tesseract psm 3 behaviour).
        let words = vec![
            word("Left", 10, 10, 40, 20),
            word("one", 55, 10, 30, 20),
            word("Right", 400, 10, 45, 20),
            word("zwei", 450, 10, 40, 20),
            word("two", 10, 40, 30, 20),
            word("drei", 400, 40, 40, 20),
        ];
        let keys = vec![
            (1, 1001, 1),
            (1, 1001, 2),
            (1, 1001, 3),
            (1, 1001, 4),
            (1, 1002, 1),
            (1, 1002, 2),
        ];
        let doc = TextDocument {
            lines: group_words(words, &keys, 600),
            image_w: 600,
            image_h: 200,
        };
        assert_eq!(
            doc.lines.iter().map(|l| l.text()).collect::<Vec<_>>(),
            vec!["Left one", "two", "Right zwei", "drei"]
        );
        assert_eq!(doc.span_text((0, 0), (1, 0)).as_deref(), Some("Left one\ntwo"));
    }

    #[test]
    fn span_stays_inside_start_column() {
        let doc = two_column_doc();
        // Drag from first word of left column to a word in the right column:
        // selection must clamp at the end of the left column.
        let text = doc.span_text((0, 0), (2, 1)).expect("span");
        assert_eq!(text, "Left one\ntwo");
        let rects = doc.span_rects((0, 0), (2, 1));
        assert_eq!(rects.len(), 3);
        // Backwards drag normalizes.
        assert_eq!(doc.span_text((1, 0), (0, 0)).as_deref(), Some("Left one\ntwo"));
    }

    #[test]
    fn filtering_masks_redacted_and_off_crop_words() {
        let doc = two_column_doc();
        let redactions = [Rect::new(0.0, 0.0, 100.0, 35.0)]; // covers "Left one"
        let crop = PixelRect::new(0, 0, 600, 200);
        let filtered = doc.filtered(&redactions, crop);
        assert_eq!(filtered.full_text(), "two\nRight zwei\ndrei");
        // Crop to the right column only.
        let filtered = doc.filtered(&[], PixelRect::new(350, 0, 250, 200));
        assert_eq!(filtered.full_text(), "Right zwei\ndrei");
        // Word mostly covered (>50%) is masked even if center is outside.
        let tiny = Rect::new(12.0, 12.0, 20.0, 16.0);
        let filtered = doc.filtered(&[tiny], crop);
        assert!(!filtered.full_text().contains("Left"));
    }

    #[test]
    fn word_and_line_hit_testing() {
        let doc = two_column_doc();
        assert_eq!(doc.word_at((20.0, 15.0), 2.0), Some((0, 0)));
        assert_eq!(doc.line_at((420.0, 45.0), 2.0), Some(3));
        assert_eq!(doc.nearest_word((390.0, 44.0)), Some((3, 0)));
        assert!(doc.word_at((300.0, 150.0), 2.0).is_none());
    }

    #[test]
    fn tsv_parsing_back_maps_scale_and_pad() {
        let tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n\
                   5\t1\t1\t1\t1\t1\t116\t216\t100\t40\t92\tHello\n\
                   5\t1\t1\t1\t1\t2\t226\t216\t80\t40\t10\tlowconf\n\
                   4\t1\t1\t1\t1\t0\t116\t216\t190\t40\t-1\t\n";
        let plan = PreprocessPlan {
            scale: 2.0,
            pad: 16,
            invert: true,
        };
        let (words, keys) = parse_tsv(tsv, &plan, 800, 600, 30.0);
        assert_eq!(words.len(), 1, "low-conf word dropped");
        assert_eq!(words[0].rect, PixelRect::new(50, 100, 50, 20));
        assert_eq!(keys, vec![(1, 1001, 1)]);
    }

    #[test]
    fn preprocess_plan_polarity_and_scale() {
        let dark = plan_for(1200, 700, 40.0);
        assert!(dark.invert);
        assert_eq!(dark.scale, 1.0);
        let small_light = plan_for(500, 200, 240.0);
        assert!(!small_light.invert);
        assert_eq!(small_light.scale, 2.0);
        let huge = plan_for(2560, 1440, 240.0);
        assert!(huge.scale < 1.0 && huge.scale > 0.6, "huge captures downscale: {}", huge.scale);
    }

    #[test]
    fn empty_document_is_quiet() {
        let doc = TextDocument::new(800, 600);
        assert!(doc.is_empty());
        assert_eq!(doc.full_text(), "");
        assert!(doc.span_text((0, 0), (0, 0)).is_none());
    }
}
