//! When a recording was made, as the file itself says: for sorting camera and phone clips by the
//! time they were shot (the auto edit puts several clips in shooting order).
//!
//! - MP4 / MOV: the QuickTime `com.apple.quicktime.creationdate` key (ISO 8601 with the camera's
//!   time zone: phones write it), else the `©day` atom, else the `mvhd` creation time (UTC by the
//!   specification; many cameras write their local time there);
//! - Matroska / WebM: the segment's `DateUTC`.
//!
//! Every value is checked for being a plausible shooting date (1990–2100): files written by tools
//! that leave the field 0 or garbage give `None`, and the caller falls back to the file date.

use filmcraft_media::SharedReader;

/// Seconds between 1904-01-01 (QuickTime epoch) and 1970-01-01 (Unix epoch).
const QT_EPOCH_OFFSET: i64 = 2_082_844_800;
/// Seconds between 1970-01-01 and 2001-01-01 (the Matroska epoch).
const MKV_EPOCH_OFFSET: i64 = 978_307_200;
/// 1990-01-01 and 2100-01-01 as Unix seconds: the plausible range for a shooting date.
const EARLIEST: i64 = 631_152_000;
const LATEST: i64 = 4_102_444_800;

fn plausible(t: i64) -> Option<i64> {
    (EARLIEST..LATEST).contains(&t).then_some(t)
}

/// Where a capture time came from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CaptureSource {
    /// A metadata date with a time zone (`com.apple.quicktime.creationdate`, `©day`).
    Metadata,
    /// The container header (`mvhd` creation time, Matroska `DateUTC`).
    Header,
}

/// The capture time of a media file as Unix seconds (UTC), read from its container headers.
/// `name` picks the container by extension (with a sniff of the first bytes as a fallback).
pub fn capture_time(name: &str, reader: SharedReader) -> Option<(i64, CaptureSource)> {
    let ext = name.rsplit('.').next().unwrap_or("").to_ascii_lowercase();
    let mut head = [0u8; 12];
    let sniffed = reader.read_at(0, &mut head).is_ok();
    let is_mkv = matches!(ext.as_str(), "mkv" | "webm" | "mka") || (sniffed && head[..4] == [0x1A, 0x45, 0xDF, 0xA3]);
    if is_mkv {
        let file = filmcraft_matroska::open(crate::Src(reader)).ok()?;
        let ns = file.info.date_utc?;
        return plausible(MKV_EPOCH_OFFSET.checked_add(ns.checked_div(1_000_000_000)?)?).map(|t| (t, CaptureSource::Header));
    }
    let is_mp4 = matches!(ext.as_str(), "mp4" | "mov" | "m4v" | "3gp" | "3g2" | "qt") || (sniffed && &head[4..8] == b"ftyp");
    if !is_mp4 {
        return None;
    }
    let file = filmcraft_isobmff::open(crate::Src(reader)).ok()?;
    for key in ["com.apple.quicktime.creationdate", "©day", "date"] {
        if let Some(t) = file.metadata.get(key).and_then(parse_iso8601).and_then(plausible) {
            return Some((t, CaptureSource::Metadata));
        }
    }
    let t = i64::try_from(file.creation_time).ok()?.checked_sub(QT_EPOCH_OFFSET)?;
    plausible(t).map(|t| (t, CaptureSource::Header))
}

/// Days from 1970-01-01 to the given civil date (proleptic Gregorian).
fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

/// An ISO 8601 date-time as Unix seconds: `2024-05-01T12:34:56+0900`, `2024-05-01 12:34:56Z`,
/// `2024-05-01T12:34:56.123+09:00`, or a bare date (`2024-05-01`, midnight UTC). Without a zone
/// the time is taken as UTC. `None` for anything else.
pub fn parse_iso8601(s: &str) -> Option<i64> {
    let s = s.trim();
    let b = s.as_bytes();
    let num = |a: usize, n: usize| -> Option<i64> {
        let part = s.get(a..a.checked_add(n)?)?;
        if part.bytes().all(|c| c.is_ascii_digit()) { part.parse().ok() } else { None }
    };
    let (y, mo, d) = (num(0, 4)?, num(5, 2)?, num(8, 2)?);
    if b.get(4) != Some(&b'-') || b.get(7) != Some(&b'-') || !(1..=12).contains(&mo) || !(1..=31).contains(&d) {
        return None;
    }
    let mut secs = days_from_civil(y, mo, d).checked_mul(86_400)?;
    if b.len() == 10 {
        return Some(secs);
    }
    if !matches!(b.get(10), Some(b'T' | b't' | b' ')) || b.get(13) != Some(&b':') {
        return None;
    }
    let (h, mi) = (num(11, 2)?, num(14, 2)?);
    let mut i = 16;
    let mut sec = 0;
    if b.get(16) == Some(&b':') {
        sec = num(17, 2)?;
        i = 19;
        if b.get(i) == Some(&b'.') || b.get(i) == Some(&b',') {
            i += 1;
            while b.get(i).is_some_and(u8::is_ascii_digit) {
                i += 1;
            }
        }
    }
    if h > 23 || mi > 59 || sec > 60 {
        return None;
    }
    secs = secs.checked_add(h * 3600 + mi * 60 + sec)?;
    match b.get(i) {
        None | Some(b'Z' | b'z') => Some(secs),
        Some(&sign @ (b'+' | b'-')) => {
            let zh = num(i + 1, 2)?;
            let zm = match b.get(i + 3) {
                Some(b':') => num(i + 4, 2)?,
                Some(_) => num(i + 3, 2)?,
                None => 0,
            };
            if zh > 18 || zm > 59 {
                return None;
            }
            let off = zh * 3600 + zm * 60;
            // local = UTC + offset, so UTC = local − offset
            Some(if sign == b'+' { secs - off } else { secs + off })
        }
        Some(_) => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn iso8601_forms() {
        // 2024-05-01T03:34:56Z = 1714534496
        assert_eq!(parse_iso8601("2024-05-01T03:34:56Z"), Some(1_714_534_496));
        assert_eq!(parse_iso8601("2024-05-01T12:34:56+0900"), Some(1_714_534_496));
        assert_eq!(parse_iso8601("2024-05-01T12:34:56+09:00"), Some(1_714_534_496));
        assert_eq!(parse_iso8601("2024-05-01 12:34:56.250+09:00"), Some(1_714_534_496));
        assert_eq!(parse_iso8601("2024-04-30T22:34:56-05:00"), Some(1_714_534_496));
        assert_eq!(parse_iso8601("2024-05-01T03:34:56"), Some(1_714_534_496));
        assert_eq!(parse_iso8601("1970-01-01"), Some(0));
        assert_eq!(parse_iso8601("2024-05-01T03:34Z"), Some(1_714_534_440));
        for bad in ["", "2024", "2024-13-01", "2024-05-01X03:00", "2024-05-01T25:00:00Z", "２０２４-05-01", "2024-05-01T03:34:56+9", "2024-05-01T03:34:56 junk"]
        {
            assert_eq!(parse_iso8601(bad), None, "{bad}");
        }
    }

    #[test]
    fn hostile_bytes_give_none() {
        let r: SharedReader = std::sync::Arc::new(filmcraft_media::reader::MemReader(vec![0u8; 3].into()));
        assert_eq!(capture_time("x.mp4", r), None);
        let r: SharedReader = std::sync::Arc::new(filmcraft_media::reader::MemReader(vec![0xFFu8; 64].into()));
        assert_eq!(capture_time("x.mkv", r.clone()), None);
        assert_eq!(capture_time("x.txt", r), None);
    }
}
