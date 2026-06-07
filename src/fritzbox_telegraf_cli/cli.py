from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Iterable


SERVICE_TYPES = {
    "device": "DeviceInfo",
    "wan": "WANCommonInterfaceConfig",
    "ppp": "WANPPPConnection",
    "dsl": "WANDSLInterfaceConfig",
    "fiber": "X_AVM-DE_WANFiber",
    "wlan": "WLANConfiguration",
    "hosts": "Hosts",
}
DEFAULT_COLLECT = tuple(SERVICE_TYPES)
IGD_CONFIG = "X_AVM-DE_IGDConfig"


@dataclass(frozen=True)
class Service:
    service_type: str
    service_id: str
    control_url: str

    @property
    def short_type(self) -> str:
        return self.service_type.rsplit(":", 2)[-2]

    @property
    def short_id(self) -> str:
        return self.service_id.rsplit(":", 1)[-1]


@dataclass(frozen=True)
class Metric:
    name: str
    tags: dict[str, str]
    fields: dict[str, Any]
    timestamp_ns: int

    def as_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "tags": self.tags,
            "fields": self.fields,
            "timestamp": self.timestamp_ns,
        }


class TR064Client:
    def __init__(
        self,
        url: str,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 10.0,
        opener: urllib.request.OpenerDirector | None = None,
    ) -> None:
        parsed = urllib.parse.urlsplit(url)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError("URL must include scheme and host")

        url_user = urllib.parse.unquote(parsed.username or "")
        url_password = urllib.parse.unquote(parsed.password or "")
        self.username = username if username is not None else url_user
        self.password = password if password is not None else url_password
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        self.base_url = urllib.parse.urlunsplit(
            (parsed.scheme, f"{host}{port}", parsed.path or "/", "", "")
        )
        self.source = host
        self.timeout = timeout
        self.opener = opener or self._build_opener()

    def _build_opener(self) -> urllib.request.OpenerDirector:
        handlers: list[urllib.request.BaseHandler] = []
        if self.username or self.password:
            mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
            mgr.add_password(None, self.base_url, self.username or "", self.password or "")
            handlers.extend(
                [
                    urllib.request.HTTPDigestAuthHandler(mgr),
                    urllib.request.HTTPBasicAuthHandler(mgr),
                ]
            )
        return urllib.request.build_opener(*handlers)

    def url_for(self, path_or_url: str) -> str:
        return urllib.parse.urljoin(self.base_url, path_or_url)

    def get_xml(self, path_or_url: str) -> ET.Element:
        request = urllib.request.Request(self.url_for(path_or_url))
        with self.opener.open(request, timeout=self.timeout) as response:
            return ET.fromstring(response.read())

    def post_soap(self, service: Service, action: str) -> dict[str, str]:
        body = (
            '<?xml version="1.0"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            "<s:Body>"
            f'<u:{action} xmlns:u="{service.service_type}" />'
            "</s:Body>"
            "</s:Envelope>"
        ).encode()
        request = urllib.request.Request(
            self.url_for(service.control_url),
            data=body,
            headers={
                "Content-Type": 'text/xml; charset="utf-8"',
                "SOAPAction": f'"{service.service_type}#{action}"',
            },
            method="POST",
        )
        with self.opener.open(request, timeout=self.timeout) as response:
            root = ET.fromstring(response.read())
        return {
            local_name(child.tag): child.text or ""
            for child in root.findall(".//")
            if local_name(child.tag).startswith("New")
        }

    def services(self) -> list[Service]:
        services: list[Service] = []
        for descriptor in ("/tr64desc.xml", "/igddesc.xml"):
            try:
                root = self.get_xml(descriptor)
            except (urllib.error.URLError, ET.ParseError):
                continue
            services.extend(parse_services(root))
        return services


def parse_services(root: ET.Element) -> list[Service]:
    parsed: list[Service] = []
    for service in root.findall(".//{*}service"):
        values = {local_name(child.tag): child.text or "" for child in service}
        if values.get("serviceType") and values.get("controlURL"):
            parsed.append(
                Service(
                    service_type=values["serviceType"],
                    service_id=values.get("serviceId", values["serviceType"]),
                    control_url=values["controlURL"],
                )
            )
    return parsed


def gather(client: TR064Client, collect: Iterable[str]) -> list[Metric]:
    services = client.services()
    by_type: dict[str, list[Service]] = {}
    for service in services:
        by_type.setdefault(service.short_type, []).append(service)

    metrics: list[Metric] = []
    for item in collect:
        short_type = SERVICE_TYPES[item]
        for service in by_type.get(short_type, []):
            metrics.extend(gather_service(client, service, by_type))
    return metrics


def gather_service(
    client: TR064Client, service: Service, by_type: dict[str, list[Service]]
) -> list[Metric]:
    timestamp = time.time_ns()
    tags = {"source": client.source, "service": service.short_id}
    short_type = service.short_type
    if short_type == "DeviceInfo":
        info = client.post_soap(service, "GetInfo")
        return [Metric("fritzbox_device", tags, fields(info, DEVICE_FIELDS), timestamp)]
    if short_type == "WANCommonInterfaceConfig":
        return [gather_wan(client, service, by_type, timestamp, tags)]
    if short_type == "WANPPPConnection":
        info = client.post_soap(service, "GetInfo")
        return [Metric("fritzbox_ppp", tags, fields(info, PPP_FIELDS), timestamp)]
    if short_type == "WANDSLInterfaceConfig":
        return [gather_dsl(client, service, timestamp, tags)]
    if short_type == "X_AVM-DE_WANFiber":
        return [gather_fiber(client, service, timestamp, tags)]
    if short_type == "WLANConfiguration":
        return [gather_wlan(client, service, timestamp, tags)]
    if short_type == "Hosts":
        return gather_hosts(client, service, timestamp, tags)
    return []


def gather_wan(
    client: TR064Client,
    service: Service,
    by_type: dict[str, list[Service]],
    timestamp: int,
    tags: dict[str, str],
) -> Metric:
    info = client.post_soap(service, "GetCommonLinkProperties")
    values = fields(info, WAN_FIELDS)
    igd_services = by_type.get(IGD_CONFIG, [])
    if igd_services:
        addon = client.post_soap(igd_services[0], "GetAddonInfos")
        values["total_bytes_sent"] = int_value(addon.get("NewX_AVM-DE_TotalBytesSent64"))
        values["total_bytes_received"] = int_value(
            addon.get("NewX_AVM-DE_TotalBytesReceived64")
        )
    else:
        values["total_bytes_sent"] = int_value(
            client.post_soap(service, "GetTotalBytesSent").get("NewTotalBytesSent")
        )
        values["total_bytes_received"] = int_value(
            client.post_soap(service, "GetTotalBytesReceived").get("NewTotalBytesReceived")
        )
    return Metric("fritzbox_wan", tags, values, timestamp)


def gather_dsl(
    client: TR064Client, service: Service, timestamp: int, tags: dict[str, str]
) -> Metric:
    info = client.post_soap(service, "GetInfo")
    metric_tags = {**tags, "status": info.get("NewStatus", "")}
    stats = (
        client.post_soap(service, "GetStatisticsTotal")
        if info.get("NewStatus") == "Up"
        else {}
    )
    return Metric(
        "fritzbox_dsl",
        metric_tags,
        {**fields(info, DSL_INFO_FIELDS), **fields(stats, DSL_STATS_FIELDS)},
        timestamp,
    )


def gather_fiber(
    client: TR064Client, service: Service, timestamp: int, tags: dict[str, str]
) -> Metric:
    info = client.post_soap(service, "GetInfo")
    stats = client.post_soap(service, "GetStatistics")
    return Metric(
        "fritzbox_fiber",
        tags,
        {**fields(info, FIBER_INFO_FIELDS), **fields(stats, FIBER_STATS_FIELDS)},
        timestamp,
    )


def gather_wlan(
    client: TR064Client, service: Service, timestamp: int, tags: dict[str, str]
) -> Metric:
    info = client.post_soap(service, "GetInfo")
    total = (
        client.post_soap(service, "GetTotalAssociations")
        if info.get("NewStatus") == "Up"
        else {}
    )
    channel = int_value(info.get("NewChannel"))
    metric_tags = {
        **tags,
        "status": info.get("NewStatus", ""),
        "ssid": info.get("NewSSID", ""),
        "channel": str(channel),
        "band": wlan_band(info.get("NewX_AVM-DE_FrequencyBand", ""), channel),
    }
    return Metric(
        "fritzbox_wlan",
        metric_tags,
        {"total_associations": int_value(total.get("NewTotalAssociations"))},
        timestamp,
    )


def gather_hosts(
    client: TR064Client, service: Service, timestamp: int, tags: dict[str, str]
) -> list[Metric]:
    path = client.post_soap(service, "X_AVM-DE_GetMeshListPath").get(
        "NewX_AVM-DE_MeshListPath"
    )
    if not path:
        return []
    resp = client.opener.open(client.url_for(path))
    mesh = json.loads(resp.read())
    metrics: list[Metric] = []
    for connection in mesh_connections(mesh):
        metric_tags = {
            **tags,
            "node": connection["node"],
            "node_role": connection["node_role"],
            "node_ap": connection["node_ap"],
            "node_ap_role": connection["node_ap_role"],
            "link_type": connection["link_type"],
            "link_name": connection["link_name"],
        }
        metric_fields = {
            "max_data_rate_tx": int_value(connection["max_data_rate_tx"]),
            "max_data_rate_rx": int_value(connection["max_data_rate_rx"]),
            "cur_data_rate_tx": int_value(connection["cur_data_rate_tx"]),
            "cur_data_rate_rx": int_value(connection["cur_data_rate_rx"]),
        }
        metrics.append(Metric("fritzbox_hosts", metric_tags, metric_fields, timestamp))
    return metrics


def mesh_connections(mesh: dict[str, Any]) -> list[dict[str, Any]]:
    nodes_by_uid = {n["uid"]: n for n in mesh.get("nodes", [])}
    ifaces_by_uid: dict[str, dict[str, Any]] = {}
    for node in mesh.get("nodes", []):
        for iface in node.get("node_interfaces", []):
            ifaces_by_uid[iface["uid"]] = iface

    seen: set[str] = set()
    connections: list[dict[str, Any]] = []
    for node in mesh.get("nodes", []):
        for iface in node.get("node_interfaces", []):
            for link in iface.get("node_links", []):
                uid = link.get("uid", "")
                if uid in seen:
                    continue
                seen.add(uid)
                n1 = nodes_by_uid.get(link.get("node_1_uid", ""), {})
                n2 = nodes_by_uid.get(link.get("node_2_uid", ""), {})
                ni1 = ifaces_by_uid.get(link.get("node_interface_1_uid", ""), {})
                connections.append(
                    {
                        "node": n2.get("device_name", link.get("node_2_uid", "")),
                        "node_role": n2.get("mesh_role", "unknown"),
                        "node_ap": n1.get("device_name", link.get("node_1_uid", "")),
                        "node_ap_role": n1.get("mesh_role", "unknown"),
                        "link_type": link.get("type", ""),
                        "link_name": ni1.get("name", ""),
                        "max_data_rate_tx": link.get("max_data_rate_tx"),
                        "max_data_rate_rx": link.get("max_data_rate_rx"),
                        "cur_data_rate_tx": link.get("cur_data_rate_tx"),
                        "cur_data_rate_rx": link.get("cur_data_rate_rx"),
                    }
                )
    return connections


DEVICE_FIELDS = {
    "NewUpTime": "uptime",
    "NewModelName": "model_name",
    "NewSerialNumber": "serial_number",
    "NewHardwareVersion": "hardware_version",
    "NewSoftwareVersion": "software_version",
}
WAN_FIELDS = {
    "NewLayer1UpstreamMaxBitRate": "layer1_upstream_max_bit_rate",
    "NewLayer1DownstreamMaxBitRate": "layer1_downstream_max_bit_rate",
    "NewX_AVM-DE_UpstreamCurrentMaxSpeed": "upstream_current_max_speed",
    "NewX_AVM-DE_DownstreamCurrentMaxSpeed": "downstream_current_max_speed",
}
PPP_FIELDS = {
    "NewUptime": "uptime",
    "NewUpstreamMaxBitRate": "upstream_max_bit_rate",
    "NewDownstreamMaxBitRate": "downstream_max_bit_rate",
}
DSL_INFO_FIELDS = {
    "NewUpstreamCurrRate": "upstream_curr_rate",
    "NewDownstreamCurrRate": "downstream_curr_rate",
    "NewUpstreamMaxRate": "upstream_max_rate",
    "NewDownstreamMaxRate": "downstream_max_rate",
    "NewUpstreamNoiseMargin": "upstream_noise_margin",
    "NewDownstreamNoiseMargin": "downstream_noise_margin",
    "NewUpstreamAttenuation": "upstream_attenuation",
    "NewDownstreamAttenuation": "downstream_attenuation",
    "NewUpstreamPower": "upstream_power",
    "NewDownstreamPower": "downstream_power",
}
DSL_STATS_FIELDS = {
    "NewReceiveBlocks": "receive_blocks",
    "NewTransmitBlocks": "transmit_blocks",
    "NewCellDelin": "cell_delin",
    "NewLinkRetrain": "link_retrain",
    "NewInitErrors": "init_errors",
    "NewInitTimeouts": "init_timeouts",
    "NewLossOfFraming": "loss_of_framing",
    "NewErroredSecs": "errored_secs",
    "NewSeverelyErroredSecs": "severly_errored_secs",
    "NewFECErrors": "fec_errors",
    "NewATUCFECErrors": "atuc_fec_errors",
    "NewHECErrors": "hec_errors",
    "NewATUCHECErrors": "atuc_hec_errors",
    "NewCRCErrors": "crc_errors",
    "NewATUCCRCErrors": "atuc_crc_errors",
}
FIBER_INFO_FIELDS = {
    "NewOpticalSignalLevel": "optical_signal_level",
    "NewLowerOpticalThreshold": "lower_optical_threshold",
    "NewUpperOpticalThreshold": "upper_optical_threshold",
    "NewTransmitOpticalLevel": "transmit_optical_level",
    "NewLowerTransmitPowerThreshold": "lower_transmit_power_threshold",
    "NewUpperTransmitPowerThreshold": "upper_transmit_power_threshold",
    "NewSFPVendor": "sfp_vendor",
    "NewSFPPartNumber": "sfp_part_number",
    "NewSFPSerialNumber": "sfp_serial_number",
    "NewSFPType": "sfp_type",
    "NewTXWaveLength": "tx_wave_length",
    "NewFiberMode": "fiber_mode",
}
FIBER_STATS_FIELDS = {
    "NewBytesSent": "bytes_sent",
    "NewBytesReceived": "bytes_received",
    "NewPacketsSent": "packets_sent",
    "NewPacketsReceived": "packets_received",
    "NewPacketErrorsSent": "packet_errors_sent",
    "NewPacketErrorsReceived": "packet_errors_received",
    "NewPacketsMulticast": "packets_multicast",
    "NewConnectionRateDown": "connection_rate_down",
    "NewConnectionRateUp": "connection_rate_up",
    "NewBestTrainState": "best_train_state",
    "NewResyncs": "resyncs",
    "NewMinutesInShowtime": "minutes_in_showtime",
}


def fields(values: dict[str, str], mapping: dict[str, str]) -> dict[str, Any]:
    return {field: typed_value(values.get(key, "")) for key, field in mapping.items()}


def typed_value(value: str) -> Any:
    if value == "":
        return ""
    try:
        return int(value)
    except ValueError:
        return value


def int_value(value: str | None) -> int:
    try:
        return int(value or 0)
    except ValueError:
        return 0


def wlan_band(value: str, channel: int) -> str:
    if value:
        return value
    if 1 <= channel <= 14:
        return "2400"
    if 36 <= channel <= 177:
        return "5000"
    return ""


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]




def line_protocol(metric: Metric) -> str:
    tags = ",".join(
        f"{escape_key(key)}={escape_key(value)}"
        for key, value in sorted(metric.tags.items())
        if value != ""
    )
    fields_part = ",".join(
        f"{escape_key(key)}={field_value(value)}"
        for key, value in sorted(metric.fields.items())
    )
    measurement = escape_key(metric.name)
    series = f"{measurement},{tags}" if tags else measurement
    return f"{series} {fields_part} {metric.timestamp_ns}"


def escape_key(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace(" ", "\\ ").replace(",", "\\,").replace("=", "\\=")


def field_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return f"{value}i"
    if isinstance(value, float):
        return repr(value)
    return json.dumps(str(value), ensure_ascii=False)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://fritz.box:49000/")
    parser.add_argument("--username")
    parser.add_argument("--password")
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument(
        "--collect",
        action="append",
        choices=tuple(SERVICE_TYPES),
        help="Collection to query. Repeatable. Defaults to all.",
    )
    parser.add_argument("--format", choices=("line", "json"), default="line")
    return parser.parse_args(argv)


def run(argv: list[str]) -> int:
    args = parse_args(argv)
    client = TR064Client(args.url, args.username, args.password, args.timeout)
    metrics = gather(client, args.collect or DEFAULT_COLLECT)
    if args.format == "json":
        print(json.dumps([metric.as_json() for metric in metrics], indent=2))
    else:
        for metric in metrics:
            print(line_protocol(metric))
    return 0


def main() -> None:
    raise SystemExit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()
