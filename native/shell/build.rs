//! Build script for linking process-local Fontconfig and PangoFT2 font registration.

fn main() {
    println!("cargo:rustc-link-lib=fontconfig");
    println!("cargo:rustc-link-lib=pangoft2-1.0");
}
