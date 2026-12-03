// Default parameters for standalone builds; run_zig.sh stages runtime overrides into its build sandbox.
pub const nodes: usize = 65_536;
pub const slots: usize = 4_096;
pub const requests: usize = 20_000;
pub const safe_tuned: bool = false;
