//! Read keyboard illumination from the Linux LED class, including firmware changes.

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

#[derive(Default)]
pub struct KeyboardBacklights(BTreeMap<String, (u32, u32)>);

impl KeyboardBacklights {
    pub fn read(root: &Path) -> Self {
        let Ok(entries) = fs::read_dir(root) else {
            return Self::default();
        };
        Self(
            entries
                .flatten()
                .filter_map(|entry| {
                    let name = entry.file_name().into_string().ok()?;
                    let function = name.rsplit(':').next()?;
                    if function != "kbd_backlight" && !function.starts_with("kbd_backlight-") {
                        return None;
                    }
                    let path = entry.path();
                    let read = |attr| {
                        fs::read_to_string(path.join(attr))
                            .ok()?
                            .trim()
                            .parse::<u32>()
                            .ok()
                    };
                    let brightness = read("brightness")?;
                    let maximum = read("max_brightness")?;
                    (maximum > 0 && brightness <= maximum).then_some((name, (brightness, maximum)))
                })
                .collect(),
        )
    }

    pub fn update(&mut self, current: Self) -> Option<i64> {
        let changed = current.0.iter().find_map(|(name, &(brightness, maximum))| {
            let &(previous, _) = self.0.get(name)?;
            (brightness != previous).then(|| {
                let maximum = i64::from(maximum);
                (i64::from(brightness) * 100 + maximum / 2) / maximum
            })
        });
        *self = current;
        changed
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn observes_firmware_levels_on_all_keyboard_leds_without_announcing_hotplug() {
        let root =
            std::env::temp_dir().join(format!("kanso-keyboard-backlight-{}", std::process::id()));
        for (name, maximum) in [
            ("tpacpi::kbd_backlight", "2"),
            ("usb:rgb:kbd_backlight-1", "255"),
            ("input3::capslock", "1"),
        ] {
            let device = root.join(name);
            fs::create_dir_all(&device).expect("create LED");
            fs::write(device.join("brightness"), "0").expect("write brightness");
            fs::write(device.join("max_brightness"), maximum).expect("write maximum");
        }
        let mut current = KeyboardBacklights::default();
        let mut sample = || current.update(KeyboardBacklights::read(&root));
        assert_eq!(sample(), None);
        fs::write(root.join("input3::capslock/brightness"), "1").expect("caps lock");
        assert_eq!(sample(), None);
        fs::write(root.join("tpacpi::kbd_backlight/brightness"), "1").expect("first level");
        assert_eq!(sample(), Some(50));
        fs::write(root.join("usb:rgb:kbd_backlight-1/brightness"), "255").expect("full level");
        assert_eq!(sample(), Some(100));
        fs::write(root.join("tpacpi::kbd_backlight/brightness"), "0").expect("off");
        assert_eq!(sample(), Some(0));
        fs::remove_dir_all(&root).expect("remove LEDs");
        assert_eq!(sample(), None);
    }

    #[test]
    fn missing_led_class_root_is_quietly_empty() {
        // Desktops and many USB keyboards have no kbd_backlight LED device.
        let missing = Path::new("/nonexistent/kanso-leds");
        let mut current = KeyboardBacklights::default();
        assert_eq!(current.update(KeyboardBacklights::read(missing)), None);
    }
}
