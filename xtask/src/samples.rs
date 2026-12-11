//! `cargo xtask samples`: write the sample data for trying features (docs/samples.md).
//!
//! The work is done by the engine's `make_samples` example, so the samples are built with the
//! same commands the app uses.

use std::process::Command;

pub fn run_task(args: &[String]) -> Result<(), String> {
    let mut cmd = Command::new(env!("CARGO"));
    cmd.current_dir(super::root()).args(["run", "--release", "-p", "filmcraft-engine", "--example", "make_samples"]);
    // narration talks HTTP to a voice app, which is only built in when asked for
    if args.iter().any(|a| a == "--speech") {
        cmd.args(["--features", "tts"]);
    }
    cmd.arg("--").args(args);
    super::run(&mut cmd)
}
