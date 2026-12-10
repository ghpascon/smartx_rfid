from .protocol import on_off, validate_int, validate_ipv4, validate_text


class NetworkCommands:
    """Network, Wi-Fi and webhook commands for X714.

    Changing network parameters while connected through that same network
    (TCP) may drop the link; ``hotspot_name`` only applies after a restart.
    """

    # ------------------------------------------------------------------
    # Hotspot
    # ------------------------------------------------------------------
    def set_hotspot(self, enabled: bool) -> None:
        self.hotspot = on_off(enabled, "hotspot") == "on"
        self.write(f"#hotspot:{'on' if self.hotspot else 'off'}")

    def set_hotspot_name(self, name: str) -> None:
        """Hotspot SSID (applied after restart). Empty restores the default."""
        self.write(f"#hotspot_name:{validate_text(name, 'hotspot_name')}")

    # ------------------------------------------------------------------
    # Ethernet
    # ------------------------------------------------------------------
    def set_dhcp(self, enabled: bool) -> None:
        self.write(f"#dhcp:{on_off(enabled, 'dhcp')}")

    def set_static_ip(self, ip: str) -> None:
        self.write(f"#static_ip:{validate_ipv4(ip, 'ip')}")

    def set_gateway_ip(self, ip: str) -> None:
        self.write(f"#gateway_ip:{validate_ipv4(ip, 'gateway')}")

    def set_subnet_mask(self, mask: str) -> None:
        self.write(f"#subnet_mask:{validate_ipv4(mask, 'subnet_mask')}")

    # ------------------------------------------------------------------
    # Wi-Fi (station)
    # ------------------------------------------------------------------
    def set_wifi_ssid(self, ssid: str) -> None:
        self.write(f"#wifi_ssid:{validate_text(ssid, 'ssid', allow_empty=False)}")

    def set_wifi_password(self, password: str) -> None:
        """Set the Wi-Fi password (never logged)."""
        self.write(f"#wifi_password:{validate_text(password, 'password')}", False)

    def set_wifi(self, ssid: str, password: str) -> None:
        """Set SSID and password."""
        self.set_wifi_ssid(ssid)
        self.set_wifi_password(password)

    # ------------------------------------------------------------------
    # Webhook
    # ------------------------------------------------------------------
    def set_webhook(self, enabled: bool) -> None:
        self.write(f"#webhook:{on_off(enabled, 'webhook')}")

    def set_webhook_url(self, url: str) -> None:
        url = validate_text(url, "url", allow_empty=False)
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        self.write(f"#webhook_url:{url}")

    def set_webhook_interval(self, milliseconds: int) -> None:
        self.write(f"#webhook_interval:{validate_int(milliseconds, 'interval', 1)}")
