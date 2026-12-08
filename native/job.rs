//! Windows: start a process that ends when this one does, whatever it has started in between.
//!
//! The process starts inside a job, from its first instruction. The job ends it when the job's last handle
//! closes, which happens however this process ends, and lets whatever it starts leave the job: a service
//! started on purpose stays. Each program in a chain holds its own child this way, and so does the
//! python.exe of a virtual environment, which holds the interpreter it starts.
//! It inherits its three standard handles and no others. Declared here, so the build needs no crates.
#![allow(dead_code)] // each program that includes this uses a part of it
use std::ffi::{c_void, OsStr, OsString};
use std::fs::File;
use std::io::{Error, ErrorKind, Read, Result};
use std::os::windows::ffi::OsStrExt;
use std::os::windows::io::{AsRawHandle, FromRawHandle};
use std::process::Command;
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicPtr, Ordering};

type Raw = *mut c_void;

#[repr(C)]
struct StartupInfo {
    size: u32,
    texts: [*mut u16; 3],
    numbers: [u32; 7],
    flags: u32,
    show: u16,
    reserved: u16,
    reserved2: *mut u8,
    streams: [Raw; 3],
    attributes: Raw,
}
#[repr(C)]
struct ProcessInfo {
    process: Raw,
    thread: Raw,
    ids: [u32; 2],
}
/// JOBOBJECT_EXTENDED_LIMIT_INFORMATION, of which only the limit flags are set.
#[repr(C)]
struct Limits {
    times: [u64; 2],
    flags: u32,
    rest: [u64; 15],
}
#[link(name = "kernel32")]
extern "system" {
    fn CreateJobObjectW(security: *const c_void, name: *const u16) -> Raw;
    fn SetInformationJobObject(job: Raw, class: i32, info: *const c_void, size: u32) -> i32;
    fn TerminateJobObject(job: Raw, code: u32) -> i32;
    fn CreatePipe(read: *mut Raw, write: *mut Raw, security: *const c_void, size: u32) -> i32;
    fn PeekNamedPipe(pipe: Raw, to: *mut c_void, size: u32, read: *mut u32, available: *mut u32, left: *mut u32) -> i32;
    fn GetStdHandle(which: u32) -> Raw;
    fn SetHandleInformation(handle: Raw, mask: u32, flags: u32) -> i32;
    fn InitializeProcThreadAttributeList(list: Raw, count: u32, flags: u32, size: *mut usize) -> i32;
    fn UpdateProcThreadAttribute(list: Raw, flags: u32, which: usize, value: *const c_void, size: usize, old: *mut c_void, back: *mut usize) -> i32;
    fn DeleteProcThreadAttributeList(list: Raw);
    fn CreateProcessW(program: *const u16, line: *mut u16, process: *const c_void, thread: *const c_void, inherit: i32, flags: u32, environment: *const c_void, directory: *const u16, startup: *mut StartupInfo, info: *mut ProcessInfo) -> i32;
    fn WaitForSingleObject(handle: Raw, milliseconds: u32) -> u32;
    fn GetExitCodeProcess(process: Raw, code: *mut u32) -> i32;
    fn TerminateProcess(process: Raw, code: u32) -> i32;
    fn CloseHandle(handle: Raw) -> i32;
    fn CreateEventW(security: *const c_void, manual: i32, set: i32, name: *const u16) -> Raw;
    fn SetEvent(event: Raw) -> i32;
    fn WaitForMultipleObjects(count: u32, handles: *const Raw, all: i32, milliseconds: u32) -> u32;
    fn SetConsoleCtrlHandler(handler: Option<extern "system" fn(u32) -> i32>, add: i32) -> i32;
}
const KILL_ON_JOB_CLOSE: u32 = 0x2000;
const SILENT_BREAKAWAY_OK: u32 = 0x1000;
const EXTENDED_LIMITS: i32 = 9;
const JOB_LIST: usize = 0x2000D;
const HANDLE_LIST: usize = 0x20002;
const EXTENDED_STARTUPINFO: u32 = 0x8_0000;
const UNICODE_ENVIRONMENT: u32 = 0x400;
const USE_STREAMS: u32 = 0x100;
const INHERIT: u32 = 1;
const FOREVER: u32 = u32::MAX;
const CONTROL_C_EXIT: u32 = 0xC000_013A; // the exit code Windows itself gives

/// A handle closed when it goes.
struct Owned(Raw);
impl Drop for Owned {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.0);
        }
    }
}

fn check(ok: i32) -> Result<()> {
    if ok == 0 {
        Err(Error::last_os_error())
    } else {
        Ok(())
    }
}

fn job() -> Result<Owned> {
    let job = unsafe { CreateJobObjectW(null(), null()) };
    if job.is_null() {
        return Err(Error::last_os_error());
    }
    let job = Owned(job);
    let limits = Limits {
        times: [0; 2],
        flags: KILL_ON_JOB_CLOSE | SILENT_BREAKAWAY_OK,
        rest: [0; 15],
    };
    let size = std::mem::size_of::<Limits>() as u32;
    check(unsafe { SetInformationJobObject(job.0, EXTENDED_LIMITS, &limits as *const _ as *const c_void, size) })?;
    Ok(job)
}

/// What the child gets as its standard streams.
pub enum Streams {
    /// This process's own.
    Own,
    /// A pipe each for stdin and stdout, and nothing for stderr.
    Pipes,
}

pub struct Child {
    process: Owned,
    job: Option<Owned>,
    /// Why the child is in no job of its own, when that failed. It runs all the same.
    pub unheld: Option<Error>,
    pub stdin: Option<File>,
    stdout: Option<File>,
}

impl Child {
    /// The exit code, once it has ended.
    pub fn try_wait(&self) -> Option<u32> {
        match unsafe { WaitForSingleObject(self.process.0, 0) } {
            0 => Some(self.code()),
            _ => None,
        }
    }
    pub fn wait(&self) -> u32 {
        unsafe { WaitForSingleObject(self.process.0, FOREVER) };
        self.code()
    }
    fn code(&self) -> u32 {
        let mut code = 1;
        unsafe { GetExitCodeProcess(self.process.0, &mut code) };
        code
    }
    /// End it, and not what it has started.
    pub fn end(&self) {
        unsafe {
            match &self.job {
                Some(job) => TerminateJobObject(job.0, 1),
                None => TerminateProcess(self.process.0, 1),
            };
        }
    }
    /// Add what its stdout pipe holds now to `bytes`, without waiting for more: a process it started may
    /// keep the pipe open, and write to it, after it has ended.
    pub fn read(&mut self, bytes: &mut Vec<u8>) {
        let Some(pipe) = &mut self.stdout else { return };
        let mut available = 0;
        let seen = unsafe { PeekNamedPipe(pipe.as_raw_handle(), null_mut(), 0, null_mut(), &mut available, null_mut()) };
        if seen == 0 || available == 0 {
            return;
        }
        let mut chunk = vec![0; available as usize];
        if let Ok(count) = pipe.read(&mut chunk) {
            bytes.extend_from_slice(&chunk[..count]);
        }
    }
}

/// `text` as one argument of a command line, as a C program reads it back.
fn quote(text: &OsStr, line: &mut Vec<u16>) {
    const QUOTE: u16 = b'"' as u16;
    const BACKSLASH: u16 = b'\\' as u16;
    let units: Vec<u16> = text.encode_wide().collect();
    let plain = !units.is_empty() && !units.iter().any(|u| [QUOTE, 32, 9, 10, 11].contains(u));
    if plain {
        line.extend(units);
        return;
    }
    line.push(QUOTE);
    let mut backslashes = 0;
    for unit in units {
        if unit == BACKSLASH {
            backslashes += 1;
        } else {
            if unit == QUOTE {
                line.extend(std::iter::repeat(BACKSLASH).take(backslashes + 1));
            }
            backslashes = 0;
        }
        line.push(unit);
    }
    line.extend(std::iter::repeat(BACKSLASH).take(backslashes));
    line.push(QUOTE);
}

/// This process's environment with the command's own changes, as CreateProcess takes it: sorted by name.
fn environment(command: &Command) -> Vec<u16> {
    let upper = |name: &OsStr| name.to_string_lossy().to_uppercase();
    let mut all: std::collections::BTreeMap<String, (OsString, OsString)> =
        std::env::vars_os().map(|(name, value)| (upper(&name), (name, value))).collect();
    for (name, value) in command.get_envs() {
        match value {
            Some(value) => all.insert(upper(name), (name.into(), value.into())),
            None => all.remove(&upper(name)),
        };
    }
    let mut block = Vec::new();
    for (name, value) in all.values() {
        block.extend(name.encode_wide());
        block.push(b'=' as u16);
        block.extend(value.encode_wide());
        block.push(0);
    }
    block.push(0);
    block
}

/// Start the program and arguments of `command`, whose path must be absolute: nothing is searched for.
pub fn spawn(command: &Command, streams: Streams, hold: bool) -> Result<Child> {
    let program = command.get_program();
    let mut line = Vec::new();
    quote(program, &mut line);
    for argument in command.get_args() {
        line.push(32);
        quote(argument, &mut line);
    }
    start(program, line, Some(environment(command)), streams, hold)
}

/// Start `program` with the command line `line`, its environment this process's own when none is given.
/// With `hold`, it is in a job from its first instruction. When Windows refuses the job, such as inside a
/// job that takes no other, it starts without one and `unheld` says why.
pub fn start(program: &OsStr, mut line: Vec<u16>, environment: Option<Vec<u16>>, streams: Streams, hold: bool) -> Result<Child> {
    let wide: Vec<u16> = program.encode_wide().collect();
    if !std::path::Path::new(program).is_absolute() || wide.contains(&0) || line.contains(&0) {
        return Err(Error::new(ErrorKind::InvalidInput, "not a program's full path"));
    }
    let path: Vec<u16> = wide.into_iter().chain([0]).collect();
    line.push(0);
    let (own, ends) = match streams {
        Streams::Own => (Vec::new(), std_handles()),
        Streams::Pipes => {
            let (input, to_child) = pipe()?;
            let (from_child, output) = pipe()?;
            let nothing = File::options().write(true).open("NUL")?;
            let ends = [input.as_raw_handle(), output.as_raw_handle(), nothing.as_raw_handle()];
            (vec![input, output, nothing, to_child, from_child], ends)
        }
    };
    let (mut held, mut unheld) = match hold.then(job) {
        Some(Ok(job)) => (Some(job), None),
        Some(Err(error)) => (None, Some(error)),
        None => (None, None),
    };
    let process = match create(&path, &line, environment.as_deref(), &ends, held.as_ref()) {
        Err(error) if held.is_some() => {
            // The same start without the job: when that fails too, the job wasn't the reason.
            let process = create(&path, &line, environment.as_deref(), &ends, None)?;
            held = None;
            unheld = Some(error);
            process
        }
        started => started?,
    };
    let mut own = own.into_iter().skip(3); // the child's ends close here
    Ok(Child { process, job: held, unheld, stdin: own.next(), stdout: own.next() })
}

/// A pipe's two ends, for reading and for writing, neither of them inherited.
fn pipe() -> Result<(File, File)> {
    let (mut read, mut write) = (null_mut(), null_mut());
    check(unsafe { CreatePipe(&mut read, &mut write, null(), 0x1_0000) })?;
    Ok(unsafe { (File::from_raw_handle(read), File::from_raw_handle(write)) })
}

fn std_handles() -> [Raw; 3] {
    [-10i32, -11, -12].map(|which| unsafe { GetStdHandle(which as u32) })
}

fn create(path: &[u16], line: &[u16], environment: Option<&[u16]>, ends: &[Raw; 3], job: Option<&Owned>) -> Result<Owned> {
    let mut handles: Vec<Raw> = Vec::new();
    for &end in ends {
        // A process without a console, or with a stream closed, has none to give.
        if !end.is_null() && end as isize != -1 && !handles.contains(&end) && unsafe { SetHandleInformation(end, INHERIT, INHERIT) } != 0 {
            handles.push(end);
        }
    }
    let jobs = [job.map_or(null_mut(), |job| job.0)];
    let mut size = 0;
    unsafe { InitializeProcThreadAttributeList(null_mut(), 2, 0, &mut size) };
    let mut memory = vec![0u64; size / 8 + 1];
    let list = memory.as_mut_ptr() as Raw;
    check(unsafe { InitializeProcThreadAttributeList(list, 2, 0, &mut size) })?;
    struct List(Raw);
    impl Drop for List {
        fn drop(&mut self) {
            unsafe { DeleteProcThreadAttributeList(self.0) }
        }
    }
    let list = List(list);
    let attribute = |which: usize, value: &[Raw]| {
        check(unsafe { UpdateProcThreadAttribute(list.0, 0, which, value.as_ptr() as *const c_void, std::mem::size_of_val(value), null_mut(), null_mut()) })
    };
    if job.is_some() {
        attribute(JOB_LIST, &jobs)?;
    }
    if !handles.is_empty() {
        attribute(HANDLE_LIST, &handles)?;
    }
    let mut startup: StartupInfo = unsafe { std::mem::zeroed() };
    startup.size = std::mem::size_of::<StartupInfo>() as u32;
    startup.flags = USE_STREAMS;
    startup.streams = *ends;
    startup.attributes = list.0;
    let mut info: ProcessInfo = unsafe { std::mem::zeroed() };
    let mut line = line.to_vec(); // CreateProcessW may write to it
    let block = environment.map_or(null(), |block| block.as_ptr() as *const c_void);
    let inherit = !handles.is_empty() as i32;
    let started = unsafe {
        CreateProcessW(path.as_ptr(), line.as_mut_ptr(), null(), null(), inherit, EXTENDED_STARTUPINFO | UNICODE_ENVIRONMENT, block, null(), &mut startup, &mut info)
    };
    let failed = Error::last_os_error();
    for &end in &handles {
        // Not for a later child, nor for one another thread starts.
        unsafe { SetHandleInformation(end, INHERIT, 0) };
    }
    if started == 0 {
        return Err(failed);
    }
    drop(Owned(info.thread));
    Ok(Owned(info.process))
}

/// Set at Ctrl-C or Ctrl-Break, which the child gets too. Made by `notice_ctrl_c`, and never closed.
static INTERRUPTED: AtomicPtr<c_void> = AtomicPtr::new(null_mut());

extern "system" fn interrupted(event: u32) -> i32 {
    if event > 1 {
        return 0; // the console closing, a log-off or a shutdown: the default, which ends this process
    }
    unsafe { SetEvent(INTERRUPTED.load(Ordering::SeqCst)) };
    1
}

/// From here Ctrl-C doesn't end this process, which waits for its child instead (`wait_or_interrupt`).
pub fn notice_ctrl_c() {
    unsafe {
        let event = CreateEventW(null(), 1, 0, null());
        if !event.is_null() {
            INTERRUPTED.store(event, Ordering::SeqCst);
            SetConsoleCtrlHandler(Some(interrupted), 1);
        }
    }
}

impl Child {
    /// The exit code once it has ended. After a Ctrl-C it has `grace` milliseconds to end by itself.
    pub fn wait_or_interrupt(&self, grace: u32) -> u32 {
        let event = INTERRUPTED.load(Ordering::SeqCst);
        if !event.is_null() {
            let either = [self.process.0, event];
            if unsafe { WaitForMultipleObjects(2, either.as_ptr(), 0, FOREVER) } == 1
                && unsafe { WaitForSingleObject(self.process.0, grace) } != 0
            {
                self.end();
                return CONTROL_C_EXIT;
            }
        }
        self.wait()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(arguments: &[&str]) -> String {
        let mut line = Vec::new();
        for (index, argument) in arguments.iter().enumerate() {
            if index > 0 {
                line.push(32);
            }
            quote(OsStr::new(argument), &mut line);
        }
        String::from_utf16(&line).unwrap()
    }
    #[test]
    fn arguments_are_quoted_as_a_c_program_reads_them() {
        assert_eq!(line(&["a", "a b", ""]), r#"a "a b" """#);
        assert_eq!(line(&[r#"say "hi""#, r"C:\dir\", r"C:\my dir\"]), r#""say \"hi\"" C:\dir\ "C:\my dir\\""#);
        assert_eq!(line(&[r#"a\"b"#, "x\ny"]), "\"a\\\\\\\"b\" \"x\ny\"");
    }
    #[test]
    fn limits_have_the_size_windows_expects() {
        assert_eq!(std::mem::size_of::<Limits>(), 144);
        assert_eq!(std::mem::size_of::<StartupInfo>(), 112);
    }
    #[test]
    fn a_program_without_a_full_path_isnt_searched_for() {
        assert_eq!(spawn(&Command::new("cmd"), Streams::Pipes, true).err().unwrap().kind(), ErrorKind::InvalidInput);
    }
    fn cmd(text: &str) -> Command {
        let mut command = Command::new(std::env::var_os("COMSPEC").unwrap());
        command.args(["/d", "/c"]).args(text.split(' '));
        command
    }
    #[test]
    fn output_exit_code_and_environment_with_and_without_a_job() {
        for hold in [true, false] {
            let mut command = cmd("echo %JOB_TEST%& exit 7");
            command.env("JOB_TEST", "caf\u{e9}").env_remove("PATH");
            let mut child = spawn(&command, Streams::Pipes, hold).unwrap();
            assert!(child.unheld.is_none());
            assert_eq!(child.job.is_some(), hold);
            assert_eq!(child.wait(), 7);
            let mut bytes = Vec::new();
            child.read(&mut bytes);
            assert!(bytes.starts_with(b"caf") && bytes.len() > 5, "{bytes:?}");
        }
    }
    #[test]
    fn ending_it_doesnt_wait_for_it() {
        let child = spawn(&cmd("pause"), Streams::Pipes, true).unwrap();
        assert_eq!(child.try_wait(), None);
        child.end();
        assert_eq!(child.wait(), 1);
    }
}
