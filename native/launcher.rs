//! Windows: the `kaiusap.exe` that is on the PATH. It starts the installed version's own kaiusap.exe, with the
//! same arguments, streams and exit code, and has no other part in what that does.
//!
//! The versions are folders in `%USERPROFILE%\.local\share\kaiusap\versions`. The file `current` beside them
//! names one: its name in UTF-8, with at most one line end. The installer replaces that file in one rename.
//! This program never picks another version. With none it can start (no `current`, a folder that isn't a finished
//! version, or one whose Python is gone), a `hook` gets a message for the user and exit code 0, as from a plugin's
//! own launcher when kaiusap isn't installed; anything else fails.
//!
//! Compiled by itself, apart from the engine: `rustc --edition=2021 native/launcher.rs`.
#[cfg(not(windows))]
compile_error!("the launcher is for Windows; elsewhere a link leads to the installed kaiusap");

mod job;

use std::ffi::{OsStr, OsString};
use std::io::{Read, Write};
use std::os::windows::ffi::OsStrExt;
use std::path::{Path, PathBuf};

/// The file, in the versions folder, that names the version to start.
const CURRENT: &str = "current";
/// The mark the installer writes last in a version's folder: without it, the folder isn't a version.
const MARK: &str = "kaiusap-version.json";
const LONGEST_NAME: usize = 100;
/// After a Ctrl-C, how long the version's kaiusap.exe has to end. It gives its Python 1 s of that.
const GRACE_MS: u32 = 3000;

#[link(name = "kernel32")]
extern "system" {
    fn GetCommandLineW() -> *const u16;
}

/// The version a `current` file names, or what is wrong with the file.
fn name(bytes: &[u8]) -> Result<&str, &'static str> {
    if bytes.len() > LONGEST_NAME + 2 {
        return Err("is too long to name a version");
    }
    let text = std::str::from_utf8(bytes).map_err(|_| "isn't UTF-8")?;
    let name = text.strip_suffix('\n').map_or(text, |line| line.strip_suffix('\r').unwrap_or(line));
    if name.is_empty() {
        return Err("is empty");
    }
    if folder_name(name) {
        Ok(name)
    } else {
        Err("doesn't name a version")
    }
}

/// Whether `name` can only be a folder's own name: no path, no drive, no stream, no device, and not `current`.
fn folder_name(name: &str) -> bool {
    let plain = |byte: u8| byte.is_ascii_alphanumeric() || b"._+-".contains(&byte);
    // Windows takes a device's name before the first dot, and drops dots at a name's end.
    let stem = name.split('.').next().unwrap_or("").to_ascii_uppercase();
    let numbered = stem.len() == 4 && (stem.starts_with("COM") || stem.starts_with("LPT"));
    name.len() <= LONGEST_NAME
        && name.bytes().all(plain)
        && name.starts_with(|first: char| first.is_ascii_alphanumeric())
        && !name.ends_with('.')
        && !numbered
        && !["CON", "PRN", "AUX", "NUL"].contains(&stem.as_str())
        && !name.eq_ignore_ascii_case(CURRENT)
}

/// The versions folder, in the user's home folder as kaiusap finds it.
fn versions(home: Option<OsString>) -> Result<PathBuf, String> {
    let home = PathBuf::from(home.unwrap_or_default());
    if !home.is_absolute() {
        return Err("USERPROFILE isn't a folder's full path".into());
    }
    Ok(home.join(".local").join("share").join("kaiusap").join("versions"))
}

/// The program of the version that `current` names.
fn program(versions: &Path) -> Result<PathBuf, String> {
    let current = versions.join(CURRENT);
    let wrong = |what: &str| format!("{} {what}", current.display());
    let bytes = read_current(&current).map_err(|error| match error.kind() {
        std::io::ErrorKind::NotFound => wrong("is missing"),
        _ => wrong(&format!("can't be read ({error})")),
    })?;
    let name = name(&bytes).map_err(wrong)?;
    let folder = versions.join(name);
    let program = folder.join("Scripts").join("kaiusap.exe");
    let gone = || wrong(&format!("names {name}, which isn't installed"));
    // Links resolved, so that a folder that only leads elsewhere isn't taken for a version.
    let inside = std::fs::canonicalize(versions).map_err(|_| gone())?.join(name);
    let found = std::fs::canonicalize(&folder).map_err(|_| gone())?;
    let target = std::fs::canonicalize(&program).map_err(|_| gone())?;
    let same = |a: &Path, b: &Path| a.to_string_lossy().eq_ignore_ascii_case(&b.to_string_lossy());
    if !same(&found, &inside) || !target.starts_with(&found) {
        return Err(wrong(&format!("names {name}, which leads out of the versions folder")));
    }
    // Only a folder the installer finished counts: its mark is written last.
    if !target.is_file() || !found.join(MARK).is_file() {
        return Err(gone());
    }
    // The Python the folder was built with, which its kaiusap.exe starts: an uninstall takes it away. One small
    // read and one look at a folder, so a working start costs next to nothing more.
    match python_home(&found) {
        Some(home) if home.is_dir() => Ok(program),
        Some(home) => Err(format!("the Python that {name} was built with is gone ({})", home.display())),
        None => Err(gone()),
    }
}

/// The bytes of `current`, tried again 5 ms apart when an open fails for a moment. While the installer renames a new
/// one into place, a start can, rarely, find no file for under 5 ms: that is tried for up to 20 ms. Another program
/// such as a virus scanner may hold it open for longer: that is tried for up to 50 ms. A start that works waits for
/// nothing, and one with no `current` at all waits 20 ms before it says so.
fn read_current(current: &Path) -> std::io::Result<Vec<u8>> {
    let mut tries = 0;
    loop {
        let mut bytes = Vec::new();
        match std::fs::File::open(current).and_then(|file| file.take(LONGEST_NAME as u64 + 3).read_to_end(&mut bytes)) {
            Ok(_) => return Ok(bytes),
            Err(error) if tries < momentary(error.raw_os_error()) => {
                tries += 1;
                std::thread::sleep(std::time::Duration::from_millis(5));
            }
            Err(error) => return Err(error),
        }
    }
}

/// How many times an open that failed with this Windows error is tried again.
fn momentary(code: Option<i32>) -> u32 {
    match code {
        Some(2 | 3) => 4,   // file or path not found: the moment of a rename
        Some(5 | 32) => 10, // access denied, sharing violation: another program has it open
        _ => 0,
    }
}

/// `home` in a folder's pyvenv.cfg: the folder of the Python it was built with.
fn python_home(folder: &Path) -> Option<PathBuf> {
    let mut text = String::new();
    std::fs::File::open(folder.join("pyvenv.cfg")).ok()?.take(8192).read_to_string(&mut text).ok()?;
    home_line(&text)
}

fn home_line(text: &str) -> Option<PathBuf> {
    text.lines().find_map(|line| {
        let (key, value) = line.split_once('=')?;
        let value = value.trim();
        (key.trim().eq_ignore_ascii_case("home") && !value.is_empty()).then(|| PathBuf::from(value))
    })
}

/// What follows the program's own name in a command line, the spaces before it included, as it was given.
fn arguments(line: &[u16]) -> &[u16] {
    let mut quoted = false;
    let end = line.iter().position(|&unit| {
        quoted ^= unit == b'"' as u16;
        !quoted && (unit == b' ' as u16 || unit == b'\t' as u16)
    });
    &line[end.unwrap_or(line.len())..]
}

fn command_line() -> &'static [u16] {
    unsafe {
        let line = GetCommandLineW();
        let length = (0..).take_while(|&at| *line.add(at) != 0).count();
        std::slice::from_raw_parts(line, length)
    }
}

/// `text` as a JSON string.
fn json(text: &str) -> String {
    let mut out = String::from("\"");
    for c in text.chars() {
        match c {
            '"' | '\\' => out.extend(['\\', c]),
            c if c < ' ' => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out + "\""
}

/// What to print on stdout and stderr, and the exit code, when no version can be started.
fn failure(reason: &str, hook: bool) -> (String, String, i32) {
    let text = format!("kaiusap can't start: {reason}. Run ./install.sh.");
    if hook {
        (format!("{{\"systemMessage\": {}}}\n", json(&text)), String::new(), 0)
    } else {
        (String::new(), text + "\n", 1)
    }
}

fn start() -> Result<u32, String> {
    let program = program(&versions(std::env::var_os("USERPROFILE"))?)?;
    let mut line: Vec<u16> = vec![b'"' as u16];
    line.extend(program.as_os_str().encode_wide());
    line.push(b'"' as u16);
    line.extend(arguments(command_line()));
    job::notice_ctrl_c();
    // A child Windows refuses a job for runs all the same: it only doesn't end when this process is ended.
    job::start(program.as_os_str(), line, None, job::Streams::Own, true)
        .map(|child| child.wait_or_interrupt(GRACE_MS))
        .map_err(|error| format!("{} couldn't be started ({error})", program.display()))
}

fn main() {
    let code = start().map_or_else(
        |reason| {
            let hook = std::env::args_os().nth(1).as_deref() == Some(OsStr::new("hook"));
            let (out, err, code) = failure(&reason, hook);
            let _ = std::io::stdout().write_all(out.as_bytes());
            let _ = std::io::stderr().write_all(err.as_bytes());
            code
        },
        |code| code as i32,
    );
    std::process::exit(code)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rest(line: &str) -> String {
        String::from_utf16(arguments(&line.encode_utf16().collect::<Vec<_>>())).unwrap()
    }
    #[test]
    fn the_arguments_are_passed_on_as_given() {
        assert_eq!(rest("kaiusap"), "");
        assert_eq!(rest("kaiusap send x"), " send x");
        assert_eq!(rest(r#""C:\a b\kaiusap.exe"  a "b c""#), r#"  a "b c""#);
        assert_eq!(rest("\"C:\\a b\\kaiusap.exe\"\thook"), "\thook");
        assert_eq!(rest(r#"C:\"a b"\kaiusap.exe "\"" \\"#), r#" "\"" \\"#);
        assert_eq!(rest(r#""unfinished a b"#), "");
    }
    #[test]
    fn a_version_is_a_plain_folder_name() {
        let longest = "v".repeat(LONGEST_NAME);
        for name in ["1", "0.4.1", "0.4.1+3bf111e-20261130", "A_b", "commander", "com12", "nul1", longest.as_str()] {
            assert!(folder_name(name), "{name}");
        }
        for name in ["", ".", "..", ".hidden", "a.", "-x", "a/b", "a\\b", "..\\x", "C:", "C:x", "C:\\x", "\\\\s\\x", "a:b", "a b", " a",
            "a\tb", "caf\u{e9}", "a\0b", "a*", "a?", "a\"b", "a<b", "a|b", "%TEMP%", "current", "CURRENT", "con", "NUL", "nul.txt", "aux.1.2",
            "Com1", "lpt9.x", "a\nb", "vv".repeat(LONGEST_NAME).as_str()] {
            assert!(!folder_name(name), "{name:?}");
        }
    }
    #[test]
    fn the_current_file_holds_one_name() {
        for text in ["0.4.1", "0.4.1\n", "0.4.1\r\n"] {
            assert_eq!(name(text.as_bytes()), Ok("0.4.1"));
        }
        for (bytes, what) in [
            (&b""[..], "is empty"), (b"\n", "is empty"), (b"\r\n", "is empty"), (b" \n", "doesn't name a version"),
            (b"a\n\n", "doesn't name a version"), (b"a\nb\n", "doesn't name a version"), (b"a\r", "doesn't name a version"),
            (b"\xef\xbb\xbfa\n", "doesn't name a version"), (b"\xff\xfea\0", "isn't UTF-8"), (b"..\\a", "doesn't name a version"),
            (&[b'a'; LONGEST_NAME + 1], "doesn't name a version"), (&[b'a'; LONGEST_NAME + 3], "is too long to name a version"),
        ] {
            assert_eq!(name(bytes), Err(what), "{bytes:?}");
        }
    }
    #[test]
    fn an_open_is_tried_again_only_for_what_can_pass() {
        // 20 ms for a file missing in the moment of a rename, 50 ms for one another program holds; nothing else.
        assert_eq!([2, 3, 5, 32].map(|code| momentary(Some(code))), [4, 4, 10, 10]);
        for code in [None, Some(0), Some(1), Some(6), Some(87), Some(1920)] {
            assert_eq!(momentary(code), 0, "{code:?}");
        }
    }
    #[test]
    fn the_python_a_version_was_built_with_is_read_from_its_pyvenv_cfg() {
        let cfg = "home = C:\\Users\\x\\uv\\python\\cpython-3.12\r\nimplementation = CPython\r\nversion_info = 3.12\r\n";
        assert_eq!(home_line(cfg), Some(PathBuf::from("C:\\Users\\x\\uv\\python\\cpython-3.12")));
        assert_eq!(home_line("version_info = 3.12\nHOME=C:\\p\n"), Some(PathBuf::from("C:\\p")));
        assert_eq!(home_line("homes = C:\\x\nhome =\n"), None);
        assert_eq!(home_line(""), None);
    }
    #[test]
    fn the_versions_are_in_the_home_folder() {
        assert_eq!(versions(Some("C:\\Users\\x".into())).unwrap(), Path::new("C:\\Users\\x\\.local\\share\\kaiusap\\versions"));
        for home in [None, Some(""), Some("x"), Some("C:x"), Some("\\x")] {
            assert!(versions(home.map(OsString::from)).is_err(), "{home:?}");
        }
    }
    #[test]
    fn without_a_version_a_hook_is_told_and_anything_else_fails() {
        let text = r#"kaiusap can't start: C:\x "y" is missing. Run ./install.sh."#;
        assert_eq!(failure("C:\\x \"y\" is missing", false), (String::new(), format!("{text}\n"), 1));
        let (out, err, code) = failure("C:\\x \"y\" is missing", true);
        assert_eq!((err.as_str(), code), ("", 0));
        assert_eq!(out, "{\"systemMessage\": \"kaiusap can't start: C:\\\\x \\\"y\\\" is missing. Run ./install.sh.\"}\n");
        assert_eq!(json("caf\u{e9}\n\u{1}"), "\"caf\u{e9}\\u000a\\u0001\"");
    }
}
