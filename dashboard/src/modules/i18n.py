"""
Bilingual (简体中文 / English) Internationalization Manager for Strix Halo Command Center (v8.8.6).
Persists user language preference ('auto' | 'zh' | 'en') to ~/.config/strix-halo-dashboard/settings.json
and emits live change signals for instant zero-restart switching.
"""
import json
import os
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal


SETTINGS_FILE = Path.home() / ".config/strix-halo-dashboard/settings.json"

STRINGS = {
    "en": {
        # Navigation & Header
        "nav_hw": "Hardware",
        "nav_ops": "AI && Ops",
        "sub_chip": "395 · STRIX HALO",
        # Stats strip
        "stat_apu": "APU / POWER",
        "stat_fans": "FANS (RPM)",
        "stat_tdp": "TDP LIMITS",
        "stat_gpu": "GPU GTT / LOAD",
        "stat_bat": "BATTERY",
        "stat_disp": "DISPLAY",
        "tip_disp": "Click to toggle 60Hz / 180Hz",
        # Hardware cards
        "sec_perf": "PERFORMANCE  ·  ASUS-ARMOURY",
        "sec_uv_sys": "CPU UNDERVOLT (CO)  ·  BATTERY & SYSTEM",
        "sec_rgb": "RGB LIGHTING",
        "sec_fan": "FAN CURVE",
        "prof_emergency": "Emergency\n28W",
        "prof_battery": "Battery\n30W",
        "prof_efficient": "Efficient\n35W",
        "prof_quiet": "Silent\nStock",
        "prof_balanced": "Balanced\n45W",
        "prof_performance": "Turbo\n60W",
        "prof_gaming": "Gaming\n70W",
        "prof_maximum": "Maximum\n80W",
        "uv_stock": "Stock",
        "btn_overdrive": "Overdrive",
        "btn_bootsfx": "Boot SFX",
        "rgb_keyboard": "Keyboard",
        "rgb_backlight": "Backlight",
        "rgb_level": "Level",
        "rgb_custom": "Custom",
        "rgb_off": "Off",
        "rgb_low": "Low",
        "rgb_med": "Med",
        "rgb_high": "High",
        "rgb_rainbow": "Rainbow",
        "rgb_breathing": "Breathing",
        "btn_apply": "Apply",
        "btn_auto": "Auto",
        "tip_fan_auto": "Restore firmware auto fan curve",
        # AI & Ops page cards
        "svc_router": "Z13 AI ROUTER",
        "svc_muse": "MUSE GLIMMER 1.5",
        "svc_gufo": "QWEN4-35B (GUFO)",
        "svc_jev": "JEV / NPU",
        "svc_skydive": "MINISKYDIVE",
        "svc_clash": "CLASH CORE",
        "svc_nblink": "NodeBabyLink",
        "btn_console": "Console",
        "btn_live_mode": "Live",
        "tip_live_mode": "Toggle Dry-Run vs real mouse/keyboard control (restarts service if running)",
        "st_dry_run": "Dry",
        "st_live": "Live",
        "logs_skydive_title": "MiniSkydive-Z13 Logs (miniskydive-z13)",
        "menu_ai_skydive": "MiniSkydive (:{port})",
        "menu_open_console": "Open Web Console",
        "menu_skydive_live": "Live Control Mode (Mouse/Keys)",
        "btn_router_mon": "Monitor",
        "btn_metrics": "Metrics",
        "btn_logs": "Logs",
        "btn_clean_logs": "Clean Logs",
        "btn_start": "Start",
        "btn_stop": "Stop",
        "btn_restart": "Restart",
        "btn_selftest": "Self-Test",
        "btn_models": "Models",
        "btn_nodes": "Nodes",
        "btn_diagnose": "Diagnose",
        "btn_open_ops_full": "Open Full Ops && Maintenance Center",
        "mode_rule": "Rule",
        "mode_global": "Global",
        "mode_direct": "Direct",
        # Footer
        "btn_auto_switch": "Auto Switch",
        "btn_batt_guard": "Batt AI Guard",
        "tip_batt_guard": "Automatically stop local AI services (gufo + Muse + MiniSkydive) when switching to battery",
        "btn_ops_center": "Ops Center",
        "btn_lang_toggle": "中",
        "tip_lang_toggle": "Switch language (中文 / English)",
        # Status labels
        "st_checking": "Checking…",
        "st_serving": "Serving",
        "st_loading": "Loading",
        "st_stopped": "Stopped",
        "st_not_installed": "Not Installed",
        "st_online": "Online",
        "st_frozen": "Frozen (Cloud)",
        "st_restarting": "Restarting…",
        "st_starting": "Starting…",
        "st_stopping": "Stopping…",
        "st_testing": "Testing…",
        "st_verified": "Verified",
        "st_degraded": "Degraded",
        "st_error": "Error",
        "st_unavailable": "Unavailable",
        # Ops Maintenance Dialog
        "ops_win_title": "Ops & Maintenance Center — ROG Flow Z13",
        "ops_hdr_title": "OPS & MAINTENANCE",
        "ops_hdr_sub": "ROG Flow Z13 · Strix Halo 395 · XDNA2 NPU",
        "btn_refresh": "Refresh",
        "btn_clear": "Clear",
        "btn_close": "Close",
        "btn_done": "Done",
        "console_title": "CONSOLE OUTPUT",
        "tab_router": "Router & Muse",
        "tab_jev": "Jev / NPU",
        "tab_clash": "Clash",
        "tab_nb": "NodeBabyLink",
        "tab_sys": "System",
        # Router & Muse tab
        "rtr_card_srv": "Z13 SMART ROUTER  ·  :8082  (JEV NPU × QWEN4 × MUSE)",
        "muse_card_srv": "MUSE GLIMMER 1.5  ·  30B DENSE · 1M CTX · :8081",
        "kv_rtr_endpoint": "Gateway / Up",
        "kv_rtr_backends": "Backends",
        "kv_rtr_traffic": "Routing Split",
        "kv_rtr_jev_gate": "Jev / GPU Gate",
        "kv_rtr_warmup": "Shadow Warmup",
        "kv_rtr_ttft": "TTFT p50 / Guard",
        "lbl_rtr_policy": "Live Policy",
        "btn_shadow_warmup": "Shadow Warmup",
        "btn_guard_block": "Block Risky Cmd",
        "btn_nsfw_muse": "NSFW → Muse",
        "btn_reset_stats": "Reset Stats",
        "kv_muse_engine": "Engine / Context",
        "kv_muse_slots": "In-Flight / Slots",
        "kv_muse_tps": "Prefill / Decode",
        "kv_muse_cache": "Prefix Cache",
        "btn_rtr_selftest": "Run Full Routing Test",
        "btn_muse_bench": "Muse Quick Bench",
        "btn_recent_routes": "Recent Routes",
        "btn_rtr_logs": "Router Logs",
        "btn_muse_logs": "Muse Logs",
        "ph_router": "Run routing self-test, Muse quick bench, or inspect recent routing telemetry…",
        "logs_rtr_title": "Z13 Smart Router Logs (z13-router)",
        "logs_muse_title": "Muse Glimmer 1.5 Logs (osmos-muse-glimmer)",
        "menu_ai_router": "AI Router (:8082)",
        "menu_ai_muse": "Muse Glimmer 1.5 (:8081)",
        "menu_open_rtr_mon": "Open Router && Muse Monitor",
        # Jev tab
        "jev_card_srv": "NPU DECISION SERVER  ·  FASTFLOWLM /V1/SYSTEMONE",
        "jev_card_model": "MODEL SWITCHER  ·  FASTFLOWLM",
        "kv_active_model": "Active Model",
        "kv_endpoint": "Endpoint",
        "kv_npu": "XDNA2 NPU",
        "kv_mem_mode": "Memory / Mode",
        "lbl_npu_power": "NPU Power",
        "btn_apply_model": "Apply Model",
        "btn_pull_model": "Pull Model",
        "btn_run_selftest": "Run System-One Self-Test",
        "btn_npu_diag": "NPU + XRT Diagnostics",
        "btn_srv_logs": "Service Logs",
        "ph_jev": "Run self-test or NPU diagnostics to inspect latency and hardware state…",
        "pm_powersaver": "Powersaver",
        "pm_balanced": "Balanced",
        "pm_performance": "Performance",
        "pm_turbo": "Turbo",
        "tag_ready": "[Ready] ",
        "tag_pull": "[Pull]  ",
        # Clash tab
        "clash_card_srv": "CLASH CORE  ·  VERGE-MIHOMO UNIX SOCKET API",
        "clash_card_route": "ROUTING MODE  ·  NODE SELECTOR",
        "kv_core_port": "Core / Port",
        "kv_active_exit": "Active Exit",
        "kv_traffic": "Traffic",
        "kv_sub": "Subscription",
        "lbl_mode": "Mode",
        "btn_open_verge": "Open Clash Verge",
        "btn_apply_node": "Apply Node",
        "btn_test_proxy": "Test Proxy (204)",
        "btn_reload_yaml": "Reload YAML",
        "btn_flush_cache": "Flush Cache + Conns",
        "ph_clash": "Test proxy latency, reload YAML, or flush DNS/connections…",
        # NodeBabyLink tab
        "nb_card_srv": "NODEBABYLINK  ·  OWJDXB.SERVICE",
        "kv_peerid": "PeerID",
        "kv_mesh_ip": "Mesh IP",
        "kv_signaling": "Signaling",
        "kv_version": "Version",
        "nb_warn_frozen": (
            "Cloud signaling returned ERROR_FROZEN: control-plane heartbeat is online, "
            "but mesh tunnels are frozen. Check device quota / unfreeze this host in the NodeBabyLink App."
        ),
        "btn_probe_peers": "Probe Mesh Peers",
        "ph_nb": "Probe remote peers to verify tunnel connectivity and diagnose ERROR_FROZEN…",
        # System tab
        "sys_card_srv": "HOST TELEMETRY  ·  USER DAEMONS",
        "kv_kernel": "Kernel",
        "kv_swap": "Swap",
        "kv_memory": "Memory",
        "btn_full_health": "Run Full Health Check (systemd + gufo diagnose)",
        "ph_sys": "Run full health check to inspect failed units and gufo/NPU status…",
        # LLM Metrics dialog
        "llm_win_title": "AI Engine Metrics — gufo",
        "llm_card_gpu": "GPU MEMORY",
        "llm_card_decode": "DECODE",
        "llm_card_cache": "PREFIX CACHE",
        "llm_card_power": "POWER / UP",
        "llm_sec_engine": "ENGINE",
        "llm_sec_tokens": "TOKENS · SPECULATIVE",
        "llm_r_engine": "Engine / Mode",
        "llm_r_hw": "HW Flags",
        "llm_r_inflight": "In-Flight",
        "llm_r_deferred": "Deferred",
        "llm_r_kv": "KV Cache",
        "llm_r_ctx": "Context",
        "llm_r_gen": "Generated",
        "llm_r_prefill": "Prefilled / Cached",
        "llm_r_dec_tps": "Decode (last)",
        "llm_r_pre_tps": "Prefill (last)",
        "llm_r_draft": "Draft Accept",
        "llm_r_tpr": "Tokens / Round",
        "llm_auto_note": "Auto-refresh · 2s",
        "btn_quick_bench": "Quick Bench",
        "btn_benching": "Benching…",
        # Tray menu
        "menu_open_dash": "Open Dashboard",
        "menu_open_ops": "Open Ops && Maintenance Center",
        "menu_profiles": "Profiles (asus-armoury)",
        "menu_uv": "CPU Undervolt (CO)",
        "menu_disp_sys": "Display && System",
        "menu_batt_limit": "Battery Limit",
        "menu_rgb": "RGB Lighting",
        "menu_kb_color": "Keyboard Color",
        "menu_lb_color": "Backlight Color",
        "menu_brightness": "Brightness",
        "menu_rgb_off_all": "Turn Off All",
        "menu_ai_gufo": "Qwen4-35B (:8080)",
        "menu_metrics_bench": "Metrics && Quick Bench",
        "menu_view_logs": "View Logs",
        "menu_hw_group": "Hardware && Power",
        "menu_ai_stack": "AI Stack && Router",
        "menu_net_sys": "Network && System",
        "menu_batt_autostop": "Auto-Stop GPU Models on Battery",
        "menu_ops": "Ops && Maintenance",
        "menu_jev_manage": "Manage && Switch Model",
        "menu_clash_manage": "Manage && Switch Nodes",
        "menu_nb_diag": "Diagnose && Test Peers",
        "menu_sys_health": "System Services && Health",
        "menu_auto_adjust": "Auto Settings Adjust",
        "menu_lang": "Language / 语言",
        "menu_lang_auto": "Follow System",
        "menu_lang_zh": "简体中文",
        "menu_lang_en": "English",
        "menu_quit": "Quit",
        # Extra polish strings
        "tip_quiet_stock": "Firmware stock quiet limits",
        "tip_performance_stock": "Firmware stock performance limits",
        "unit_peers": "peers",
        "up_prefix": "up ",
        "hit_suffix": " hit",
        "disk_prefix": "disk ",
        "disk_cache": "disk cache",
        "bat_ac": "AC",
        "bat_dc": "BAT",
        "logs_jev_title": "Jev / NPU Logs (flm-decision)",
        "logs_nb_title": "NodeBabyLink Logs (Filtered)",
        "msg_probing_peers": "Probing configured mesh peers…",
    },
    "zh": {
        # Navigation & Header
        "nav_hw": "硬件控制",
        "nav_ops": "AI 与运维",
        "sub_chip": "395 · STRIX HALO",
        # Stats strip
        "stat_apu": "APU 温度 / 功耗",
        "stat_fans": "风扇转速 (RPM)",
        "stat_tdp": "功耗墙 (PL1/2/3)",
        "stat_gpu": "显存 GTT / 负载",
        "stat_bat": "电池状态",
        "stat_disp": "屏幕刷新率",
        "tip_disp": "点击切换 60Hz / 180Hz",
        # Hardware cards
        "sec_perf": "性能档位  ·  ASUS-ARMOURY",
        "sec_uv_sys": "CPU 降压 (CO)  ·  电池与系统",
        "sec_rgb": "灯效控制 (RGB)",
        "sec_fan": "自定义风扇曲线",
        "prof_emergency": "应急省电\n28W",
        "prof_battery": "离电续航\n30W",
        "prof_efficient": "高效静音\n35W",
        "prof_quiet": "原厂静音\n默认",
        "prof_balanced": "均衡模式\n45W",
        "prof_performance": "增强模式\n60W",
        "prof_gaming": "游戏满血\n70W",
        "prof_maximum": "狂暴极限\n80W",
        "uv_stock": "默认",
        "btn_overdrive": "面板超频",
        "btn_bootsfx": "开机音效",
        "rgb_keyboard": "键盘灯",
        "rgb_backlight": "背板灯",
        "rgb_level": "亮度",
        "rgb_custom": "自定义",
        "rgb_off": "关",
        "rgb_low": "低",
        "rgb_med": "中",
        "rgb_high": "高",
        "rgb_rainbow": "彩虹",
        "rgb_breathing": "呼吸",
        "btn_apply": "应用",
        "btn_auto": "自动",
        "tip_fan_auto": "恢复固件默认自动风扇策略",
        # AI & Ops page cards
        "svc_router": "Z13 智能网关",
        "svc_muse": "MUSE GLIMMER 1.5",
        "svc_gufo": "QWEN4-35B (gufo)",
        "svc_jev": "JEV / NPU",
        "svc_skydive": "MINISKYDIVE",
        "svc_clash": "CLASH 代理",
        "svc_nblink": "节点小宝",
        "btn_console": "控制台",
        "btn_live_mode": "实控",
        "tip_live_mode": "切换 Dry-Run 演练 / 真实键鼠控制（运行中会自动重启生效）",
        "st_dry_run": "演练",
        "st_live": "实控",
        "logs_skydive_title": "MiniSkydive-Z13 服务日志 (miniskydive-z13)",
        "menu_ai_skydive": "MiniSkydive (:{port})",
        "menu_open_console": "打开 Web 控制台",
        "menu_skydive_live": "真实键鼠控制 (Live)",
        "btn_router_mon": "路由监控",
        "btn_metrics": "监控",
        "btn_logs": "日志",
        "btn_clean_logs": "精简日志",
        "btn_start": "启动",
        "btn_stop": "停止",
        "btn_restart": "重启",
        "btn_selftest": "快速自测",
        "btn_models": "模型管理",
        "btn_nodes": "节点管理",
        "btn_diagnose": "诊断探测",
        "btn_open_ops_full": "打开完整运维维护中心",
        "mode_rule": "规则",
        "mode_global": "全局",
        "mode_direct": "直连",
        # Footer
        "btn_auto_switch": "插电自动切换",
        "btn_batt_guard": "离电停模型",
        "tip_batt_guard": "切换电池供电时自动停止本地 AI 服务（gufo + Muse + MiniSkydive）省电",
        "btn_ops_center": "运维中心",
        "btn_lang_toggle": "EN",
        "tip_lang_toggle": "切换语言 (中文 / English)",
        # Status labels
        "st_checking": "检测中…",
        "st_serving": "运行中",
        "st_loading": "加载中",
        "st_stopped": "已停止",
        "st_not_installed": "未安装",
        "st_online": "在线",
        "st_frozen": "云端冻结",
        "st_restarting": "重启中…",
        "st_starting": "启动中…",
        "st_stopping": "停止中…",
        "st_testing": "测试中…",
        "st_verified": "自测通过",
        "st_degraded": "降级",
        "st_error": "异常",
        "st_unavailable": "不可用",
        # Ops Maintenance Dialog
        "ops_win_title": "运维维护中心 — ROG Flow Z13",
        "ops_hdr_title": "运维与维护中心",
        "ops_hdr_sub": "ROG Flow Z13 · Strix Halo 395 · XDNA2 NPU",
        "btn_refresh": "刷新",
        "btn_clear": "清空",
        "btn_close": "关闭",
        "btn_done": "完成",
        "console_title": "命令与诊断输出",
        "tab_router": "路由与 Muse",
        "tab_jev": "Jev / NPU",
        "tab_clash": "Clash 代理",
        "tab_nb": "节点小宝",
        "tab_sys": "系统服务",
        # Router & Muse tab
        "rtr_card_srv": "Z13 智能路由网关  ·  :8082  (JEV NPU × QWEN4 × MUSE)",
        "muse_card_srv": "MUSE GLIMMER 1.5  ·  30B 稠密 · 1M 上下文 · :8081",
        "kv_rtr_endpoint": "入口 / 运行时长",
        "kv_rtr_backends": "后端在线状态",
        "kv_rtr_traffic": "路由分流统计",
        "kv_rtr_jev_gate": "Jev / 跨卡门控",
        "kv_rtr_warmup": "影子预热 / 命中",
        "kv_rtr_ttft": "TTFT p50 / 护栏",
        "lbl_rtr_policy": "实时策略",
        "btn_shadow_warmup": "影子预热",
        "btn_guard_block": "拦截高危命令",
        "btn_nsfw_muse": "NSFW → Muse",
        "btn_reset_stats": "重置计数",
        "kv_muse_engine": "引擎 / 上下文",
        "kv_muse_slots": "并发 / 磁盘槽位",
        "kv_muse_tps": "预填 / 解码均速",
        "kv_muse_cache": "前缀缓存命中",
        "btn_rtr_selftest": "运行路由全链路自测",
        "btn_muse_bench": "Muse 快速测速",
        "btn_recent_routes": "最近路由记录",
        "btn_rtr_logs": "网关日志",
        "btn_muse_logs": "Muse 日志",
        "ph_router": "点击「全链路自测」「Muse 测速」或「最近路由记录」查看实时网关与推理遥测…",
        "logs_rtr_title": "Z13 智能路由网关日志 (z13-router)",
        "logs_muse_title": "Muse Glimmer 1.5 日志 (osmos-muse-glimmer)",
        "menu_ai_router": "AI 智能网关 (:8082)",
        "menu_ai_muse": "Muse Glimmer 1.5 (:8081)",
        "menu_open_rtr_mon": "打开路由与 Muse 监控",
        # Jev tab
        "jev_card_srv": "NPU 决策模型服务  ·  FASTFLOWLM /V1/SYSTEMONE",
        "jev_card_model": "模型切换与拉取  ·  FASTFLOWLM",
        "kv_active_model": "当前模型",
        "kv_endpoint": "接口地址",
        "kv_npu": "XDNA2 NPU",
        "kv_mem_mode": "内存 / 功耗档",
        "lbl_npu_power": "NPU 功耗",
        "btn_apply_model": "切换模型",
        "btn_pull_model": "拉取模型",
        "btn_run_selftest": "运行 /v1/systemone 自测",
        "btn_npu_diag": "NPU + XRT 硬件诊断",
        "btn_srv_logs": "服务日志",
        "ph_jev": "点击「运行自测」或「硬件诊断」查看 NPU 推理延迟与置信度结果…",
        "pm_powersaver": "省电",
        "pm_balanced": "均衡",
        "pm_performance": "性能",
        "pm_turbo": "狂暴",
        "tag_ready": "[已就绪] ",
        "tag_pull": "[待拉取] ",
        # Clash tab
        "clash_card_srv": "CLASH 内核  ·  VERGE-MIHOMO UNIX SOCKET",
        "clash_card_route": "代理模式  ·  策略组节点切换",
        "kv_core_port": "内核 / 端口",
        "kv_active_exit": "当前出口节点",
        "kv_traffic": "连接 / 流量",
        "kv_sub": "订阅信息",
        "lbl_mode": "代理模式",
        "btn_open_verge": "打开 Clash Verge",
        "btn_apply_node": "应用节点",
        "btn_test_proxy": "代理连通测速 (204)",
        "btn_reload_yaml": "热重载配置",
        "btn_flush_cache": "清 DNS 缓存与连接",
        "ph_clash": "可运行代理测速、热重载 YAML 配置或清理 DNS 缓存与卡死连接…",
        # NodeBabyLink tab
        "nb_card_srv": "节点小宝异地组网  ·  OWJDXB.SERVICE",
        "kv_peerid": "设备 PeerID",
        "kv_mesh_ip": "组网 IP",
        "kv_signaling": "信令状态",
        "kv_version": "内核版本",
        "nb_warn_frozen": (
            "云端信令返回 ERROR_FROZEN：设备控制面在线，但异地组网数据隧道已被冻结。"
            "请前往节点小宝 App「异地组网 → 组网成员管理」检查设备数配额或解冻本机。"
        ),
        "btn_probe_peers": "探测组网对端",
        "ph_nb": "点击「探测组网对端」测试真实隧道连通性并自动诊断 ERROR_FROZEN…",
        # System tab
        "sys_card_srv": "主机状态  ·  用户级守护进程",
        "kv_kernel": "内核版本",
        "kv_swap": "交换分区",
        "kv_memory": "主机内存",
        "btn_full_health": "运行全机健康检查 (systemd + gufo diagnose)",
        "ph_sys": "点击「运行全机健康检查」查看异常服务与 gufo/NPU 诊断摘要…",
        # LLM Metrics dialog
        "llm_win_title": "AI 引擎监控 — gufo",
        "llm_card_gpu": "GPU 显存",
        "llm_card_decode": "解码速度",
        "llm_card_cache": "前缀缓存",
        "llm_card_power": "功耗 / 运行时长",
        "llm_sec_engine": "引擎状态",
        "llm_sec_tokens": "吞吐与投机解码",
        "llm_r_engine": "引擎 / 模式",
        "llm_r_hw": "硬件标志",
        "llm_r_inflight": "并发请求",
        "llm_r_deferred": "排队等待",
        "llm_r_kv": "KV 占用",
        "llm_r_ctx": "上下文窗口",
        "llm_r_gen": "累计生成",
        "llm_r_prefill": "预填 / 命中缓存",
        "llm_r_dec_tps": "最近解码速率",
        "llm_r_pre_tps": "最近预填速率",
        "llm_r_draft": "草稿接受率",
        "llm_r_tpr": "每轮输出",
        "llm_auto_note": "自动刷新 · 每 2 秒",
        "btn_quick_bench": "一键测速",
        "btn_benching": "测速中…",
        # Tray menu
        "menu_open_dash": "打开控制面板",
        "menu_open_ops": "打开运维维护中心",
        "menu_profiles": "性能档位 (asus-armoury)",
        "menu_uv": "CPU 降压 (CO)",
        "menu_disp_sys": "显示与系统",
        "menu_batt_limit": "充电上限",
        "menu_rgb": "RGB 灯效",
        "menu_kb_color": "键盘灯色",
        "menu_lb_color": "背板灯色",
        "menu_brightness": "键盘亮度",
        "menu_rgb_off_all": "关闭全部灯效",
        "menu_ai_gufo": "Qwen4-35B (:8080)",
        "menu_metrics_bench": "监控与一键测速",
        "menu_view_logs": "查看日志",
        "menu_hw_group": "硬件与功耗",
        "menu_ai_stack": "AI 模型与网关",
        "menu_net_sys": "网络与系统",
        "menu_batt_autostop": "离电自动停 GPU 模型",
        "menu_ops": "运维与维护",
        "menu_jev_manage": "模型管理与切换",
        "menu_clash_manage": "代理与节点切换",
        "menu_nb_diag": "诊断与对端探测",
        "menu_sys_health": "系统服务与健康检查",
        "menu_auto_adjust": "插拔电源自动调优",
        "menu_lang": "语言 / Language",
        "menu_lang_auto": "跟随系统",
        "menu_lang_zh": "简体中文",
        "menu_lang_en": "English",
        "menu_quit": "退出",
        # Extra polish strings
        "tip_quiet_stock": "固件原厂静音功耗策略",
        "tip_performance_stock": "固件原厂性能功耗策略",
        "unit_peers": "个节点",
        "up_prefix": "已运行 ",
        "hit_suffix": " 命中",
        "disk_prefix": "磁盘 ",
        "disk_cache": "磁盘缓存",
        "bat_ac": "外接电源",
        "bat_dc": "电池",
        "logs_jev_title": "Jev / NPU 服务日志 (flm-decision)",
        "logs_nb_title": "节点小宝日志 (已过滤心跳)",
        "msg_probing_peers": "正在探测已配置的组网对端…",
    },
}


def detect_system_lang():
    for var in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        val = (os.environ.get(var) or "").lower()
        if val.startswith("zh"):
            return "zh"
        if val.startswith("en"):
            return "en"
    return "en"


class I18nManager(QObject):
    """Holds active language ('zh' | 'en') and preference ('auto' | 'zh' | 'en')."""

    changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pref = self._load_pref()
        self._lang = detect_system_lang() if self._pref == "auto" else self._pref

    @property
    def pref(self):
        return self._pref

    @property
    def lang(self):
        return self._lang

    def _load_pref(self):
        try:
            if SETTINGS_FILE.exists():
                data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                p = data.get("language", "auto")
                if p in ("auto", "zh", "en"):
                    return p
        except Exception:
            pass
        return "auto"

    def _save_pref(self, pref):
        try:
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            data = {}
            if SETTINGS_FILE.exists():
                try:
                    data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            data["language"] = pref
            SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def set_pref(self, pref):
        if pref not in ("auto", "zh", "en"):
            return
        self._pref = pref
        self._save_pref(pref)
        new_lang = detect_system_lang() if pref == "auto" else pref
        if new_lang != self._lang:
            self._lang = new_lang
            self.changed.emit(new_lang)

    def toggle(self):
        """Toggle directly between zh and en."""
        self.set_pref("en" if self._lang == "zh" else "zh")

    def t(self, key):
        table = STRINGS.get(self._lang, STRINGS["en"])
        return table.get(key, STRINGS["en"].get(key, key))
