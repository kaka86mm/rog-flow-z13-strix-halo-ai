import threading

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QSystemTrayIcon

# Optional: Try to import dbus for richer desktop notifications via org.freedesktop.Notifications
try:
    import dbus
    _DBUS_AVAILABLE = True
except ImportError:
    _DBUS_AVAILABLE = False

_DBUS_LOCK = threading.Lock()

# DBus urgency levels (org.freedesktop.Notifications spec)
_URGENCY_LOW = 0
_URGENCY_NORMAL = 1
_URGENCY_CRITICAL = 2


class _TrayMsgRelay(QObject):
    """Marshals QSystemTrayIcon.showMessage onto the Qt main thread when called from worker threads."""
    show_msg = pyqtSignal(str, str, int, int)


def _send_dbus_notification(app_name, title, message, urgency_level, timeout_ms):
    """Send a desktop notification safely from any thread using a locked private DBus connection."""
    with _DBUS_LOCK:
        bus = dbus.SessionBus(private=True)
        try:
            obj = bus.get_object("org.freedesktop.Notifications", "/org/freedesktop/Notifications")
            iface = dbus.Interface(obj, "org.freedesktop.Notifications")
            hints = {"urgency": dbus.Byte(urgency_level)}
            iface.Notify(app_name, dbus.UInt32(0), "", title, message, dbus.Array([], signature="s"), hints, timeout_ms)
        finally:
            try:
                bus.close()
            except Exception:
                pass


class NotificationManager:
    """Manages desktop notifications with optional sound feedback"""

    def __init__(self, tray_icon):
        self.tray = tray_icon
        self.dbus_available = _DBUS_AVAILABLE
        self._app_name = "Strix Halo Dashboard"
        self._tray_relay = _TrayMsgRelay()
        self._tray_relay.show_msg.connect(self._show_tray_message)

    def _show_tray_message(self, title, message, icon_value, duration):
        self.tray.showMessage(
            title,
            message,
            QSystemTrayIcon.MessageIcon(icon_value),
            duration,
        )

    @property
    def app_name(self):
        """Get app name from tray's config if available."""
        try:
            return self.tray.config.get_app_name()
        except Exception:
            return self._app_name

    def notify(self, title, message, icon_type="info", duration=4000, urgency="normal"):
        """
        Send a desktop notification.

        Args:
            title: Notification title
            message: Notification body
            icon_type: "info", "warning", "error", "success"
            duration: Display duration in milliseconds
            urgency: "low", "normal", "critical"
        """
        # Map icon types
        qt_icons = {
            "info": QSystemTrayIcon.MessageIcon.Information,
            "warning": QSystemTrayIcon.MessageIcon.Warning,
            "error": QSystemTrayIcon.MessageIcon.Critical,
            "success": QSystemTrayIcon.MessageIcon.Information,
        }

        # Add emoji prefix for visual feedback
        emoji_prefix = {
            "info": "ℹ️",
            "warning": "⚠️",
            "error": "❌",
            "success": "✅",
        }

        # Format message with emoji
        formatted_title = f"{emoji_prefix.get(icon_type, '')} {title}"

        # Try DBus notification first for richer desktop integration
        if self.dbus_available:
            try:
                urgency_map = {
                    "low": _URGENCY_LOW,
                    "normal": _URGENCY_NORMAL,
                    "critical": _URGENCY_CRITICAL,
                }
                _send_dbus_notification(
                    self.app_name,
                    formatted_title,
                    message,
                    urgency_map.get(urgency, _URGENCY_NORMAL),
                    duration,
                )
                return
            except Exception:
                pass

        # Fallback to Qt system tray notification (marshaled onto main thread)
        icon = qt_icons.get(icon_type, QSystemTrayIcon.MessageIcon.Information)
        self._tray_relay.show_msg.emit(formatted_title, message, int(icon.value), int(duration))

    def notify_profile_change(self, profile, power_info=""):
        """Send notification for profile change with detailed info"""
        profile_info = {
            "emergency": ("🔋 Emergency Mode", "28W - Maximum battery preservation"),
            "battery": ("🔋 Battery Mode", "30W - Extended battery life"),
            "efficient": ("⚡ Efficient Mode", "35W - Light tasks with good performance"),
            "quiet": ("🍃 Quiet Mode", "Stock firmware quiet curve"),
            "balanced": ("⚖️ Balanced Mode", "45W - General computing (Default)"),
            "performance": ("🚀 Performance Mode", "60W - Heavy workloads"),
            "gaming": ("🎮 Gaming Mode", "70W - Optimized for gaming"),
            "maximum": ("💪 Maximum Mode", "80W - Peak performance (92W short / 93W fast)"),
        }

        title, desc = profile_info.get(profile, (f"Profile: {profile}", ""))
        message = f"{desc}\n{power_info}" if (desc and power_info) else (desc or power_info)

        # Prepend application name for clarity
        self.notify(f"{self.app_name}: {title}", message, "success", 4000)

    def notify_error(self, title, message, hint=""):
        """Send error notification with optional hint"""
        full_message = message
        if hint:
            full_message += f"\n\n💡 Tip: {hint}"
        self.notify(f"{self.app_name}: {title}", full_message, "error", 6000, "critical")
