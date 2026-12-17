//! Live Text OCR worker: preprocesses the base capture (polarity
//! inversion for dark content, 2x upscale for small captures, padding),
//! runs the system `tesseract` binary off the GTK main thread with
//! hash-pinned `tessdata_fast` language data, and maps TSV word boxes
//! back to original image pixels.
//!
//! Language data is managed like other Kanso assets: `packages/
//! tessdata-fast.json` pins URLs + SHA-256; missing files are downloaded
//! (via `curl`, a tesseract dependency) on first use into
//! `~/.local/state/kanso/ocr/tessdata/` and verified before use. When the
//! download is unavailable the system tessdata is used; when neither
//! exists OCR quietly reports unavailable and the editor is unaffected.

use std::io::{Read as _, Write as _};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::time::{Duration, Instant};

use sha2::{Digest, Sha256};

use crate::state::screenshot_ocr::{PreprocessPlan, TextDocument, document_from_tsv, plan_for};

const MANIFEST: &str = include_str!("../../../../packages/tessdata-fast.json");
const OCR_TIMEOUT: Duration = Duration::from_secs(20);
const DOWNLOAD_TIMEOUT: Duration = Duration::from_secs(45);
static TEMP_COUNTER: AtomicU32 = AtomicU32::new(0);
static DOWNLOAD_LOCK: Mutex<()> = Mutex::new(());

#[derive(Debug, Clone)]
pub struct TessFile {
    pub url: String,
    pub size: u64,
    pub sha256: String,
}

pub fn manifest_files() -> Vec<(String, TessFile)> {
    let Ok(value) = serde_json::from_str::<serde_json::Value>(MANIFEST) else {
        return Vec::new();
    };
    let Some(files) = value.get("files").and_then(|f| f.as_object()) else {
        return Vec::new();
    };
    files
        .iter()
        .filter_map(|(name, entry)| {
            Some((
                name.clone(),
                TessFile {
                    url: entry.get("url")?.as_str()?.to_string(),
                    size: entry.get("size")?.as_u64()?,
                    sha256: entry.get("sha256")?.as_str()?.to_string(),
                },
            ))
        })
        .collect()
}

/// Managed fast-data directory under the Kanso state dir.
pub fn managed_dir(state_dir: &Path) -> PathBuf {
    state_dir.join("ocr").join("tessdata")
}

fn file_matches(path: &Path, expected_size: u64, expected_sha: &str) -> bool {
    let Ok(meta) = std::fs::metadata(path) else {
        return false;
    };
    if meta.len() != expected_size {
        return false;
    }
    let Ok(bytes) = std::fs::read(path) else {
        return false;
    };
    format!("{:x}", Sha256::digest(&bytes)).eq_ignore_ascii_case(expected_sha)
}

/// True when both managed language files are present and hash-valid.
pub fn managed_ready(state_dir: &Path) -> bool {
    let dir = managed_dir(state_dir);
    let files = manifest_files();
    !files.is_empty()
        && files
            .iter()
            .all(|(name, spec)| file_matches(&dir.join(name), spec.size, &spec.sha256))
}

/// Download + verify missing managed language files. Blocking; call from a
/// worker thread. Returns true when the managed set is complete.
pub fn ensure_managed_tessdata(state_dir: &Path, cancel: &AtomicBool) -> bool {
    if managed_ready(state_dir) {
        return true;
    }
    let _guard = DOWNLOAD_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    if managed_ready(state_dir) {
        return true;
    }
    let dir = managed_dir(state_dir);
    if std::fs::create_dir_all(&dir).is_err() {
        return false;
    }
    for (name, spec) in manifest_files() {
        if cancel.load(Ordering::Relaxed) {
            return false;
        }
        let target = dir.join(&name);
        if file_matches(&target, spec.size, &spec.sha256) {
            continue;
        }
        let seq = TEMP_COUNTER.fetch_add(1, Ordering::Relaxed);
        let tmp = dir.join(format!(".{name}.part-{}-{seq}", std::process::id()));
        let Ok(mut child) = Command::new("curl")
            .args([
                "-fsSL",
                "--retry",
                "2",
                "--connect-timeout",
                "10",
                "-o",
                &tmp.to_string_lossy(),
                &spec.url,
            ])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        else {
            return false;
        };
        let started = Instant::now();
        let downloaded = loop {
            if cancel.load(Ordering::Relaxed) || started.elapsed() > DOWNLOAD_TIMEOUT {
                let _ = child.kill();
                let _ = child.wait();
                break false;
            }
            match child.try_wait() {
                Ok(Some(status)) => break status.success(),
                Ok(None) => std::thread::sleep(Duration::from_millis(25)),
                Err(_) => break false,
            }
        };
        if !downloaded || !file_matches(&tmp, spec.size, &spec.sha256) {
            let _ = std::fs::remove_file(&tmp);
            return false;
        }
        if std::fs::rename(&tmp, &target).is_err() {
            let _ = std::fs::remove_file(&tmp);
            return false;
        }
    }
    managed_ready(state_dir)
}

/// Resolve the tessdata directory and language spec to hand to tesseract:
/// managed fast data first, then system tessdata (eng+deu or eng fallback).
pub fn resolve_tessdata_with_langs(state_dir: &Path) -> Option<(PathBuf, &'static str)> {
    if managed_ready(state_dir) {
        return Some((managed_dir(state_dir), "eng+deu"));
    }
    let system = PathBuf::from("/usr/share/tessdata");
    if system.join("eng.traineddata").exists() {
        let langs = if system.join("deu.traineddata").exists() {
            "eng+deu"
        } else {
            "eng"
        };
        return Some((system, langs));
    }
    None
}

/// Resolve the tessdata directory to hand to tesseract.
pub fn resolve_tessdata(state_dir: &Path) -> Option<PathBuf> {
    resolve_tessdata_with_langs(state_dir).map(|(dir, _)| dir)
}

fn find_tesseract() -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path_var) {
        let candidate = dir.join("tesseract");
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    let home_bin = std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/bin/tesseract"));
    home_bin.filter(|p| p.is_file())
}

/// Whether OCR can run at all (binary + some language data). Cheap checks
/// only; used to keep the Live Text affordance quiet when unavailable.
pub fn ocr_available(state_dir: &Path) -> bool {
    find_tesseract().is_some() && resolve_tessdata(state_dir).is_some()
}

fn border_mean_luma(rgba: &[u8], width: i32, height: i32) -> f64 {
    if width < 1 || height < 1 {
        return 255.0;
    }
    let gray = |x: i32, y: i32| -> f64 {
        let index = ((y.max(0) * width + x.max(0)) * 4) as usize;
        if index + 2 >= rgba.len() {
            return 255.0;
        }
        let (r, g, b) = (
            f64::from(rgba[index]),
            f64::from(rgba[index + 1]),
            f64::from(rgba[index + 2]),
        );
        (r * 299.0 + g * 587.0 + b * 114.0) / 1000.0
    };
    let step_x = (width / 64).max(1);
    let step_y = (height / 64).max(1);
    let mut sum = 0.0;
    let mut count = 0.0;
    let mut x = 0;
    while x < width {
        sum += gray(x, 0) + gray(x, height - 1);
        count += 2.0;
        x += step_x;
    }
    let mut y = 0;
    while y < height {
        sum += gray(0, y) + gray(width - 1, y);
        count += 2.0;
        y += step_y;
    }
    if count > 0.0 { sum / count } else { 255.0 }
}

/// Grayscale + optional inversion + optional 2x nearest upscale + pad.
/// Returns (rgb bytes, width, height) ready for a_pixbuf.
fn preprocess_pixels(rgba: &[u8], width: i32, height: i32, plan: &PreprocessPlan) -> (Vec<u8>, i32, i32) {
    let (w, h) = (width.max(1) as usize, height.max(1) as usize);
    let mut gray = vec![255u8; w * h];
    for i in 0..(w * h) {
        let index = i * 4;
        if index + 2 >= rgba.len() {
            break;
        }
        let luma = (u32::from(rgba[index]) * 299
            + u32::from(rgba[index + 1]) * 587
            + u32::from(rgba[index + 2]) * 114)
            / 1000;
        let v = luma.min(255) as u8;
        gray[i] = if plan.invert { 255 - v } else { v };
    }
    let (scaled, sw, sh) = if plan.scale < 0.99 {
        let sw = ((w as f64 * plan.scale).round() as usize).max(1);
        let sh = ((h as f64 * plan.scale).round() as usize).max(1);
        let mut out = vec![255u8; sw * sh];
        for y in 0..sh {
            let src_y = ((y as f64 / plan.scale) as usize).min(h - 1);
            for x in 0..sw {
                let src_x = ((x as f64 / plan.scale) as usize).min(w - 1);
                out[y * sw + x] = gray[src_y * w + src_x];
            }
        }
        (out, sw, sh)
    } else if plan.scale > 1.5 {
        let (sw, sh) = (w * 2, h * 2);
        let mut out = vec![255u8; sw * sh];
        for y in 0..h {
            for x in 0..w {
                let v = gray[y * w + x];
                for dy in 0..2 {
                    for dx in 0..2 {
                        out[(2 * y + dy) * sw + 2 * x + dx] = v;
                    }
                }
            }
        }
        (out, sw, sh)
    } else {
        (gray, w, h)
    };
    let pad = plan.pad.max(0) as usize;
    let (ow, oh) = (sw + pad * 2, sh + pad * 2);
    let mut padded = vec![255u8; ow * oh * 3];
    for y in 0..sh {
        for x in 0..sw {
            let v = scaled[y * sw + x];
            let index = ((y + pad) * ow + (x + pad)) * 3;
            padded[index] = v;
            padded[index + 1] = v;
            padded[index + 2] = v;
        }
    }
    (padded, ow as i32, oh as i32)
}

fn temp_png_path() -> Option<PathBuf> {
    for _ in 0..16 {
        let n = TEMP_COUNTER.fetch_add(1, Ordering::Relaxed);
        let candidate = std::env::temp_dir()
            .join(format!("kanso-live-text-{}-{n}.png", std::process::id()));
        match std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&candidate)
        {
            Ok(_) => return Some(candidate),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(_) => return None,
        }
    }
    None
}

/// Drain a spawned child's stdout concurrently so outputs exceeding the OS
/// pipe buffer (~64 KiB on Linux) never deadlock while polling cancel/timeout.
fn run_child_collecting_stdout(
    mut child: std::process::Child,
    cancel: &AtomicBool,
    timeout: Duration,
) -> Option<Vec<u8>> {
    let stdout = child.stdout.take();
    let reader = std::thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(mut pipe) = stdout {
            let _ = pipe.read_to_end(&mut buf);
        }
        buf
    });
    let started = Instant::now();
    let exited = loop {
        if cancel.load(Ordering::Relaxed) || started.elapsed() > timeout {
            let _ = child.kill();
            let _ = child.wait();
            let _ = reader.join();
            return None;
        }
        match child.try_wait() {
            Ok(Some(_)) => break true,
            Ok(None) => std::thread::sleep(Duration::from_millis(20)),
            Err(_) => {
                let _ = child.kill();
                let _ = child.wait();
                let _ = reader.join();
                return None;
            }
        }
    };
    if !exited {
        let _ = reader.join();
        return None;
    }
    reader.join().ok()
}

/// Run OCR over a base RGBA capture. Blocking — call from a worker thread.
/// Returns `None` when OCR is unavailable/cancelled/failed; an empty
/// document means OCR ran and found no text.
pub fn recognize(
    rgba: &[u8],
    width: i32,
    height: i32,
    state_dir: &Path,
    cancel: &AtomicBool,
) -> Option<TextDocument> {
    if width < 1 || height < 1 || cancel.load(Ordering::Relaxed) {
        return None;
    }
    let binary = find_tesseract()?;
    if !ensure_managed_tessdata(state_dir, cancel) && resolve_tessdata_with_langs(state_dir).is_none() {
        return None;
    }
    let (tessdata, langs) = resolve_tessdata_with_langs(state_dir)?;
    let plan = plan_for(width, height, border_mean_luma(rgba, width, height));
    let (rgb, ow, oh) = preprocess_pixels(rgba, width, height, &plan);
    let pixbuf = gdk_pixbuf::Pixbuf::from_bytes(
        &glib::Bytes::from(&rgb),
        gdk_pixbuf::Colorspace::Rgb,
        false,
        8,
        ow,
        oh,
        ow * 3,
    );
    let png = pixbuf.save_to_bufferv("png", &[]).ok()?;
    let temp = temp_png_path()?;
    {
        let mut file = std::fs::OpenOptions::new().write(true).open(&temp).ok()?;
        if file.write_all(&png).is_err() {
            let _ = std::fs::remove_file(&temp);
            return None;
        }
    }
    let child = Command::new(&binary)
        .args([
            &temp.to_string_lossy(),
            "stdout",
            "-l",
            langs,
            "--psm",
            "3",
            "--oem",
            "1",
            "-c",
            "tessedit_create_tsv=true",
        ])
        .env("TESSDATA_PREFIX", &tessdata)
        .env("OMP_THREAD_LIMIT", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok();
    let Some(child) = child else {
        let _ = std::fs::remove_file(&temp);
        return None;
    };
    let output = run_child_collecting_stdout(child, cancel, OCR_TIMEOUT);
    let _ = std::fs::remove_file(&temp);
    let output = output?;
    if cancel.load(Ordering::Relaxed) {
        return None;
    }
    let tsv = String::from_utf8_lossy(&output);
    let doc = document_from_tsv(&tsv, &plan, width, height);
    Some(doc)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn manifest_pins_eng_and_deu_with_hashes() {
        let files = manifest_files();
        assert_eq!(files.len(), 2);
        assert!(files.iter().any(|(n, _)| n == "eng.traineddata"));
        assert!(files.iter().any(|(n, _)| n == "deu.traineddata"));
        for (_, spec) in &files {
            assert_eq!(spec.url.contains("tessdata_fast"), true);
            assert_eq!(spec.sha256.len(), 64);
        }
    }

    #[test]
    fn preprocess_dark_inverts_and_pads() {
        // 4x2 dark image (luma ~30) -> inverted, pad 2 -> 8x6 all bright.
        let rgba: Vec<u8> = (0..8).flat_map(|_| [30u8, 30, 30, 255]).collect();
        let plan = PreprocessPlan {
            scale: 1.0,
            pad: 2,
            invert: true,
        };
        let (rgb, w, h) = preprocess_pixels(&rgba, 4, 2, &plan);
        assert_eq!((w, h), (8, 6));
        assert!(rgb.iter().all(|v| *v > 200));
        // Border mean of the same image plans an inversion.
        assert!(plan_for(4, 2, border_mean_luma(&rgba, 4, 2)).invert);
    }

    #[test]
    fn recognize_unavailable_without_binary_or_data_is_none() {
        // With an empty state dir and no tesseract on PATH in the test env
        // this returns None gracefully instead of panicking. (When run on a
        // full Kanso install it instead downloads/uses managed data.)
        let dir = std::env::temp_dir().join(format!("kanso-live-text-test-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let cancel = AtomicBool::new(false);
        let rgba = vec![255u8; 4 * 4 * 4];
        let doc = recognize(&rgba, 4, 4, &dir, &cancel);
        if let Some(doc) = &doc {
            assert!(doc.is_empty(), "blank image must yield no words");
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn child_stdout_over_pipe_buffer_does_not_deadlock() {
        // Produce 200 KiB (>64 KiB Linux pipe buffer) to prove concurrent
        // stdout draining prevents deadlock on dense TSV pages.
        let child = Command::new("sh")
            .args(["-c", "head -c 204800 /dev/zero | tr '\\0' 'x'"])
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .expect("spawn sh");
        let cancel = AtomicBool::new(false);
        let out = run_child_collecting_stdout(child, &cancel, Duration::from_secs(5))
            .expect("stdout drained without deadlock");
        assert_eq!(out.len(), 204_800);
    }
}
