import io
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from fritzbox_telegraf_cli.cli import (
    TR064Client,
    gather,
    line_protocol,
    mesh_connections,
    parse_services,
)


DEVICE_XML = """\
<root xmlns="urn:dslforum-org:device-1-0">
  <serviceList>
    <service>
      <serviceType>urn:dslforum-org:service:DeviceInfo:1</serviceType>
      <serviceId>urn:DeviceInfo-com:serviceId:DeviceInfo1</serviceId>
      <controlURL>/upnp/control/deviceinfo</controlURL>
    </service>
    <service>
      <serviceType>urn:dslforum-org:service:WANCommonInterfaceConfig:1</serviceType>
      <serviceId>urn:WANCommonInterfaceConfig-com:serviceId:WANCommonInterfaceConfig1</serviceId>
      <controlURL>/upnp/control/wancommonifconfig1</controlURL>
    </service>
    <service>
      <serviceType>urn:dslforum-org:service:WANPPPConnection:1</serviceType>
      <serviceId>urn:WANPPPConnection-com:serviceId:WANPPPConnection1</serviceId>
      <controlURL>/upnp/control/wanpppconn1</controlURL>
    </service>
    <service>
      <serviceType>urn:dslforum-org:service:WANDSLInterfaceConfig:1</serviceType>
      <serviceId>urn:WANDSLInterfaceConfig-com:serviceId:WANDSLInterfaceConfig1</serviceId>
      <controlURL>/upnp/control/wandslifconfig1</controlURL>
    </service>
    <service>
      <serviceType>urn:dslforum-org:service:X_AVM-DE_WANFiber:1</serviceType>
      <serviceId>urn:X_AVM-DE_WANFiber-com:serviceId:X_AVM-DE_WANFiber1</serviceId>
      <controlURL>/upnp/control/wanfiber</controlURL>
    </service>
    <service>
      <serviceType>urn:dslforum-org:service:WLANConfiguration:1</serviceType>
      <serviceId>urn:WLANConfiguration-com:serviceId:WLANConfiguration1</serviceId>
      <controlURL>/upnp/control/wlanconfig1</controlURL>
    </service>
    <service>
      <serviceType>urn:dslforum-org:service:Hosts:1</serviceType>
      <serviceId>urn:Hosts-com:serviceId:Hosts1</serviceId>
      <controlURL>/upnp/control/hosts</controlURL>
    </service>
  </serviceList>
</root>
"""

IGD_XML = """\
<root xmlns="urn:dslforum-org:device-1-0">
  <serviceList>
    <service>
      <serviceType>urn:dslforum-org:service:X_AVM-DE_IGDConfig:1</serviceType>
      <serviceId>urn:X_AVM-DE_IGDConfig-com:serviceId:X_AVM-DE_IGDConfig1</serviceId>
      <controlURL>/upnp/control/igd</controlURL>
    </service>
  </serviceList>
</root>
"""


class Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self):
        self.requests = []

    def open(self, request, timeout=0):
        self.requests.append(request)
        url = request.full_url
        if url.endswith("/tr64desc.xml"):
            return Response(DEVICE_XML.encode())
        if url.endswith("/igddesc.xml"):
            return Response(IGD_XML.encode())
        if url.endswith("/mesh.xml"):
            return Response(MESH_XML.encode())
        service_type, action = request.headers["Soapaction"].strip('"').split("#", 1)
        short_type = service_type.rsplit(":", 2)[-2]
        return Response(SOAP[(short_type, action)].encode())


def soap_response(*items):
    body = "".join(f"<{key}>{value}</{key}>" for key, value in items)
    return f"<s:Envelope xmlns:s='http://schemas.xmlsoap.org/soap/envelope/'><s:Body>{body}</s:Body></s:Envelope>"


SOAP = {
    ("DeviceInfo", "GetInfo"): soap_response(
        ("NewUpTime", "42"),
        ("NewModelName", "FRITZ!Box Test"),
        ("NewSerialNumber", "abc"),
        ("NewHardwareVersion", "1"),
        ("NewSoftwareVersion", "8.0"),
    ),
    ("WANCommonInterfaceConfig", "GetCommonLinkProperties"): soap_response(
        ("NewLayer1UpstreamMaxBitRate", "1000"),
        ("NewLayer1DownstreamMaxBitRate", "2000"),
        ("NewX_AVM-DE_UpstreamCurrentMaxSpeed", "10"),
        ("NewX_AVM-DE_DownstreamCurrentMaxSpeed", "20"),
    ),
    ("X_AVM-DE_IGDConfig", "GetAddonInfos"): soap_response(
        ("NewX_AVM-DE_TotalBytesSent64", "12345678901"),
        ("NewX_AVM-DE_TotalBytesReceived64", "22345678901"),
    ),
    ("WANPPPConnection", "GetInfo"): soap_response(
        ("NewUptime", "99"),
        ("NewUpstreamMaxBitRate", "3000"),
        ("NewDownstreamMaxBitRate", "4000"),
    ),
    ("WANDSLInterfaceConfig", "GetInfo"): soap_response(
        ("NewStatus", "Up"),
        ("NewUpstreamCurrRate", "47"),
        ("NewDownstreamCurrRate", "249"),
        ("NewUpstreamMaxRate", "48"),
        ("NewDownstreamMaxRate", "250"),
        ("NewUpstreamNoiseMargin", "80"),
        ("NewDownstreamNoiseMargin", "60"),
        ("NewUpstreamAttenuation", "8"),
        ("NewDownstreamAttenuation", "14"),
        ("NewUpstreamPower", "498"),
        ("NewDownstreamPower", "513"),
    ),
    ("WANDSLInterfaceConfig", "GetStatisticsTotal"): soap_response(
        ("NewReceiveBlocks", "1"),
        ("NewTransmitBlocks", "2"),
        ("NewCellDelin", "3"),
        ("NewLinkRetrain", "4"),
        ("NewInitErrors", "5"),
        ("NewInitTimeouts", "6"),
        ("NewLossOfFraming", "7"),
        ("NewErroredSecs", "8"),
        ("NewSeverelyErroredSecs", "9"),
        ("NewFECErrors", "10"),
        ("NewATUCFECErrors", "11"),
        ("NewHECErrors", "12"),
        ("NewATUCHECErrors", "13"),
        ("NewCRCErrors", "14"),
        ("NewATUCCRCErrors", "15"),
    ),
    ("X_AVM-DE_WANFiber", "GetInfo"): soap_response(
        ("NewOpticalSignalLevel", "1"),
        ("NewLowerOpticalThreshold", "2"),
        ("NewUpperOpticalThreshold", "3"),
        ("NewTransmitOpticalLevel", "4"),
        ("NewLowerTransmitPowerThreshold", "5"),
        ("NewUpperTransmitPowerThreshold", "6"),
        ("NewSFPVendor", "AVM"),
        ("NewSFPPartNumber", "part"),
        ("NewSFPSerialNumber", "serial"),
        ("NewSFPType", "type"),
        ("NewTXWaveLength", "1490"),
        ("NewFiberMode", "gpon"),
    ),
    ("X_AVM-DE_WANFiber", "GetStatistics"): soap_response(
        ("NewBytesSent", "1"),
        ("NewBytesReceived", "2"),
        ("NewPacketsSent", "3"),
        ("NewPacketsReceived", "4"),
        ("NewPacketErrorsSent", "5"),
        ("NewPacketErrorsReceived", "6"),
        ("NewPacketsMulticast", "7"),
        ("NewConnectionRateDown", "8"),
        ("NewConnectionRateUp", "9"),
        ("NewBestTrainState", "10"),
        ("NewResyncs", "11"),
        ("NewMinutesInShowtime", "12"),
    ),
    ("WLANConfiguration", "GetInfo"): soap_response(
        ("NewStatus", "Up"),
        ("NewSSID", "MOCK1234"),
        ("NewChannel", "13"),
        ("NewX_AVM-DE_FrequencyBand", ""),
    ),
    ("WLANConfiguration", "GetTotalAssociations"): soap_response(
        ("NewTotalAssociations", "11"),
    ),
    ("Hosts", "X_AVM-DE_GetMeshListPath"): soap_response(
        ("NewX_AVM-DE_MeshListPath", "/mesh.xml"),
    ),
}

MESH_XML = """\
<Mesh>
  <Node>
    <Name>device#24</Name>
    <Role>client</Role>
    <Link>
      <Name>LAN:1</Name>
      <Type>LAN</Type>
      <MaxDataRateTx>1000000</MaxDataRateTx>
      <MaxDataRateRx>1000000</MaxDataRateRx>
      <CurDataRateTx>0</CurDataRateTx>
      <CurDataRateRx>0</CurDataRateRx>
      <AccessPoint>
        <Name>device#17</Name>
        <Role>slave</Role>
      </AccessPoint>
    </Link>
  </Node>
</Mesh>
"""


def test_parse_services_uses_short_ids():
    services = parse_services(ET.fromstring(DEVICE_XML))
    assert services[0].short_type == "DeviceInfo"
    assert services[0].short_id == "DeviceInfo1"


def test_gather_queries_telegraf_actions_and_uses_igd_64bit_wan_counters():
    opener = FakeOpener()
    client = TR064Client("http://user:pass@fritz.box:49000/", opener=opener)
    metrics = gather(client, ["device", "wan"])

    assert [metric.name for metric in metrics] == ["fritzbox_device", "fritzbox_wan"]
    assert metrics[0].fields["model_name"] == "FRITZ!Box Test"
    assert metrics[1].fields["total_bytes_sent"] == 12345678901
    actions = [
        request.headers["Soapaction"].strip('"').split("#", 1)[1]
        for request in opener.requests
        if request.data
    ]
    assert actions == ["GetInfo", "GetCommonLinkProperties", "GetAddonInfos"]


def test_hosts_mesh_parser_and_line_protocol_names_match_telegraf():
    opener = FakeOpener()
    client = TR064Client("http://fritz.box:49000/", opener=opener)
    metrics = gather(client, ["hosts"])

    assert len(metrics) == 1
    assert metrics[0].name == "fritzbox_hosts"
    assert metrics[0].tags["node"] == "device#24"
    assert metrics[0].fields["max_data_rate_tx"] == 1000000
    assert "fritzbox_hosts," in line_protocol(metrics[0])
    assert "max_data_rate_tx=1000000i" in line_protocol(metrics[0])


def test_all_collections_emit_telegraf_metric_families_and_fields():
    opener = FakeOpener()
    client = TR064Client("http://fritz.box:49000/", opener=opener)
    metrics = {metric.name: metric for metric in gather(client, ["ppp", "dsl", "fiber", "wlan"])}

    assert metrics["fritzbox_ppp"].fields["upstream_max_bit_rate"] == 3000
    assert metrics["fritzbox_dsl"].tags["status"] == "Up"
    assert metrics["fritzbox_dsl"].fields["severly_errored_secs"] == 9
    assert metrics["fritzbox_fiber"].fields["sfp_vendor"] == "AVM"
    assert metrics["fritzbox_fiber"].fields["connection_rate_up"] == 9
    assert metrics["fritzbox_wlan"].tags["ssid"] == "MOCK1234"
    assert metrics["fritzbox_wlan"].tags["band"] == "2400"
    assert metrics["fritzbox_wlan"].fields["total_associations"] == 11


def test_mesh_connections_extracts_expected_telegraf_tags():
    [connection] = mesh_connections(ET.fromstring(MESH_XML))
    assert connection["node_ap"] == "device#17"
    assert connection["node_ap_role"] == "slave"
    assert connection["link_type"] == "LAN"
