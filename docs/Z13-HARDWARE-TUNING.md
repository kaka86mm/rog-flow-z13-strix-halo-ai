# ROG Flow Z13 (GZ302EA, Strix Halo 128GB) Linux Hardware & Power Tuning Guide

Every system-level optimization in `system/` and `services/systemd/` has been battle-tested on **ASUS ROG Flow Z13 (2025/2026 GZ302EA, AMD Ryzen AI Max+ 395 / Radeon 8060S `gfx1151` / XDNA2 NPU / 128 GiB LPDDR5X-8000)** running Ubuntu 26.04 with Linux Kernel 7.0.

---

## 1. Kernel Boot Parameters (`system/etc/default/grub.z13.example`)

```text
ttm.pages_limit=32505856 amd_pstate=active amdgpu.dcdebugmask=0x600 kho=off
```

- **`ttm.pages_limit=32505856`**: Unlocks ~124 GiB (`32505856 * 4 KiB`) of unified GTT/TTM memory for ROCm/HIP workloads on **128GB Z13 models** (default Linux TTM cap is 50% of RAM; for 32GB/64GB models, scale this value down proportionally).
- **`amd_pstate=active`**: Enables autonomous AMD CPPC P-state scaling for lower idle wattage and snappier single-thread boost.
- **`amdgpu.dcdebugmask=0x600`**: Disables eDP Panel Self-Refresh (PSR / PSR-SU) which causes micro-stutter and sporadic freezes on the Z13's 180Hz panel.
- **`kho=off`**: Disables Kernel Handover to prevent suspend/hibernate issues on Linux 7.0 kernels.
- **Optional BIOS tip**: Set UMA Frame Buffer Size in BIOS to **512 MiB** (instead of 4 GiB) to maximize unified dynamic GTT allocation while keeping Linux page cache flexible.

---

## 2. AMDGPU Module Options (`system/etc/modprobe.d/amdgpu.conf`)

```ini
options amdgpu abmlevel=0
options amdgpu sg_display=0
options amdgpu cwsr_enable=0
```

- **`abmlevel=0`**: Disables Adaptive Backlight Management (eliminates washed-out contrast shifts on battery).
- **`sg_display=0`**: Disables scatter-gather display scanout (prevents flicker under high GTT pressure when 65+ GiB of LLM weights are resident). **Multi-monitor caveat**: forcing scanout buffers into the fixed BIOS UMA carveout with a `512 MiB` UMA size can exhaust VRAM when driving multiple external 4K/HiDPI displays — raise BIOS UMA to `2–4 GiB` or remove `sg_display=0` if you use multi-4K external monitors.
- **`cwsr_enable=0`**: Disables Compute Wavefront Save-Restore, avoiding RDNA 3.5 (`gfx1151`) ROCm wavefront register-sync hangs (note: disables GPU compute preemption; pair with `GPU_MAX_HW_QUEUES=1` + `z13-router` `GpuGate`).
- **Early KMS initramfs note**: On Ubuntu/Debian, `amdgpu` loads inside initramfs — run `sudo update-initramfs -u` after installing `/etc/modprobe.d/amdgpu.conf` (handled automatically by `./scripts/install.sh --system`).
- **Critical S0i3 Sleep Warning**: **Do NOT set `options amdgpu ppfeaturemask=0xffff7fff`!** Clearing bit 15 (`PP_GFXOFF_MASK`) prevents the APU from reaching AMD S0i3 deepest sleep (`amd_pmc: Last suspend did not reach deepest state`), draining battery heavily in sleep. Leave `ppfeaturemask` at kernel default.

---

## 3. Memory, Memlock & Swap Policy (`system/etc/sysctl.d/`, `system/etc/systemd/user.conf.d/`, `system/etc/security/limits.d/`)

```ini
vm.swappiness = 10
```

With ~83 GiB total resident (`~68–71 GiB` active LLM weights + `kv_q8` KV caches) in 121.5 GiB unified memory, keeping `vm.swappiness=10` ensures active model pages stay pinned in RAM (`Swap = 0 B`) instead of getting prematurely paged out to NVMe.

For `systemd --user` ROCm and XDNA2 NPU services (`osmos-muse-glimmer.service`, `flm-decision.service`) to raise `LimitMEMLOCK=infinity` without `Operation not permitted`, `./scripts/install.sh --system` also installs:
- `/etc/systemd/user.conf.d/99-memlock.conf` (`DefaultLimitMEMLOCK=infinity`)
- `/etc/security/limits.d/99-flm-memlock.conf` (`@render` / `@video` `soft/hard memlock unlimited`)

Also ensure your desktop user belongs to the GPU/Docker groups (`sudo usermod -aG render,video,docker $USER`) and run `sudo z13ctl setup` for non-root TDP/RGB control (for Command Center optional system-service controls, standard passwordless `sudo -n` or running without Clash/NodeBabyLink works cleanly).

---

## 4. Rock-Solid Suspend & 5-Min Hibernate

Sleep/resume on Strix Halo with 65+ GiB of pinned ROCm GTT buffers + USB4/NHI + ASUS HID + GL9755 SD reader requires **coordinated pre-sleep teardown**:

1. **`services/systemd/system/llm-sleep-guard.service` + `system/sbin/llm-sleep-guard`** (runs first `Before=sleep.target`):
   - Cleanly stops `z13-router.service` → `osmos-muse-glimmer.service` (125s grace for slot save + KFD release) → `flm-decision.service` (XDNA2 NPU) → `gufo-flashnext` Docker container.
   - Only records services that were actually running; on wake (`ExecStop`), restores them asynchronously in reverse order without blocking desktop resume.
2. **`services/systemd/system/gz302-sleep-reset.service` + `system/sbin/gz302-reset`** (runs `After=llm-sleep-guard.service`, `Before=sleep.target`):
   - Disables spurious wakeup on Thunderbolt/NHI, USB4 root bridges (`0000:00:01.1/2`), and non-essential xHCI controllers.
   - Unbinds ASUS HID (`0003:0B05:*`) to avoid resume `ENOMEM` re-probe errors and cleanly unmounts/unbinds the GL9755 `sdhci-pci` card reader; rebinds and resets on wake.
3. **`system/etc/udev/rules.d/90-z13-wakeup.rules`**:
   - Disables wakeup on ELAN9008 touchscreen/stylus, ITE8353 sensor hub, phantom `atkbd`, and ASUS lightbar (`0b05:18c6`), keeping lid switch (`PNP0C0D`), power button, and RTC wake intact.
4. **`system/etc/systemd/sleep.conf.d/99-z13.conf`**:
   - `HibernateDelaySec=5min` and `HibernateOnACPower=yes` (systemd ≥ 257; pairs with `suspend-then-hibernate` so closed-lid battery drain stays near zero). `./scripts/install.sh --system` only installs this file when `resume=` is active in `/proc/cmdline` (or `--force` is passed).

---

## 5. TDP, Undervolt & Refresh-Rate Automation

### `pwrcfg` CLI (`system/bin/pwrcfg`, powered by `z13ctl` `asus-armoury`)

| Preset | PL1 / PL2 / PL3 | PPD Mode | Recommended Workload |
|---|---:|---|---|
| `emergency` | `28 / 32 / 45 W` | `power-saver` | Ultra-long battery life |
| `battery` | `30 / 40 / 45 W` | `power-saver` | Light browsing / travel |
| `efficient` | `35 / 45 / 50 W` | `power-saver` | Quiet coding on battery |
| `quiet` / `silent` | Stock firmware | `power-saver` | Firmware quiet curve |
| `balanced` | `45 / 60 / 65 W` | `balanced` | Daily desktop work |
| `performance` | `60 / 75 / 80 W` | `performance` | Default AC AI + coding |
| `gaming` | `70 / 86 / 86 W` | `performance` | Sustained LLM prefill + vision |
| `max` (`--force`) | `80 / 92 / 93 W` | `performance` | Max sustained prefill clocks |
| `custom` | Firmware custom | — | Direct `z13ctl profile --set custom` |
| `auto` | AC → `performance`, DC → `efficient` | Auto | One-shot AC/battery profile apply |

### Verified Real-Silicon TDP + Fan Curve + Curve Optimizer Sweet Spot (GZ302EA AC, `kv_q8: true`; Qwen4 column measured on `gufo 0.44.0`, 6K prompt — `gufo 0.45.0` reaches `3239.6 / 123.1 tok/s` on 9.3K)

Stepwise benchmarking on AC power across `60/75/80W`, `75/90/93W`, `80/92/93W --force`, and CPU Curve Optimizer `0 → -10 → -15 → -20 → -25` (validated via a 32-thread per-core peak-boost CoreCycler up to `5,140 MHz` + C-state idle transitions + simultaneous 89W Muse 13.2K GPU prefill load-line droop, **`0` MCE / GPU / SMU kernel errors**):

| Setting | Muse 13.2K Cold Prefill (`kv_q8=true`) | Qwen4 6K Prefill / Decode | CPU All-Core (`mc_avg` / iters) | Load Peak Temp / Fan | Idle Acoustics |
|---|---:|---:|---:|---:|---|
| Stock `performance` (`60/75/80W`, auto fan, `CO 0`) | `514.1 tok/s` (`25.67 s`, `2122 MHz`) | `2743.5` / `96.5 tok/s` | `3213 MHz` (`1.124M`) | `82°C` / `5500 RPM` | Quiet (`~4200 RPM`) |
| `75/90/93W` + progressive fan (`CO 0`) | `553.5 tok/s` (`23.85 s`, `+7.7%`) | `2951.2` / `114.5 tok/s` | `3534 MHz` (`1.231M`, `+9.5%`) | `84°C` / `8200 RPM` | Quiet (`~4000 RPM`) |
| `80/92/93W --force` (`CO 0`) | `553.2 tok/s` (`23.87 s`, `+7.6%`) | `2960.2` / `111.4 tok/s` | `3570 MHz` (`1.250M`, `+11.2%`) | `87°C` / `8900 RPM` | **Loud (`≥50%` forced floor!)** |
| **`75/90/93W` + progressive fan + `CO -25`** | **`557.0 tok/s` (`23.70 s`, `+8.3%`, `2507 MHz` peak)** | **`2928.0` / `121.3 tok/s` (`+25.7%` dec)** | **`3772 MHz` (`1.311M`, `+16.6%`)** | `86°C` / `8900 RPM` | **Quiet (`4000 RPM` @ `57°C`)** |

- **Why `75/90/93W` beats `80/92/93W --force`**: `z13ctl` enforces a mandatory `≥50%` PWM fan floor at idle whenever `PL1 > 75W`, yet `75/90/93W` delivers `100%` of the AI prefill speedup while staying whisper-quiet below `65°C`.
- **Reproduce & persist across reboot/sleep** (automatically reapplied by `z13ctl.service` daemon; back off to `-20` if your silicon sample shows any light-idle instability):

```bash
z13ctl profile --set performance
z13ctl tdp --set 75 --pl2 90 --pl3 93
z13ctl fancurve --set "48:4%,55:10%,60:16%,65:26%,70:44%,75:64%,80:84%,85:100%"
z13ctl undervolt --set -25
z13ctl profile --save-as ai-75w-uv25
z13ctl profile --set ai-75w-uv25
# Optional: set AC_PROFILE=ai-75w-uv25 in ~/.config/strix-halo/auto.conf so Command Center restores it on AC plug-in
```

### Automatic 60Hz / 180Hz Switcher (`system/bin/z13-refresh-switcher.py` + `z13-refresh.service`)
Listens to `org.freedesktop.UPower` AC/battery events and calls GNOME Mutter `ApplyMonitorsConfig` over D-Bus to switch the Z13 panel seamlessly between **180Hz on AC** and **60Hz on battery**.
