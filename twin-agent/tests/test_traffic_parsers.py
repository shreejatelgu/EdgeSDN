import pytest
from pydantic import ValidationError

from agent.models import LiveTrafficRequest, TwinRequest
from agent.traffic import parse_iperf_tcp, parse_ping_samples, parse_ss_tcp_retransmissions


IPERF_TCP_WITH_SUM = """\
[  3] 0.0-1.0 sec 1.10 MBytes 9.23 Mbits/sec 2
[  4] 0.0-1.0 sec 1.20 MBytes 10.1 Mbits/sec 3
[SUM] 0.0-1.0 sec 2.30 MBytes 19.3 Mbits/sec 5
[  3] 1.0-2.0 sec 1.15 MBytes 9.65 Mbits/sec 4
[  4] 1.0-2.0 sec 1.25 MBytes 10.5 Mbits/sec 6
[SUM] 1.0-2.0 sec 2.40 MBytes 20.2 Mbits/sec 10
"""

IPERF_TCP_PER_STREAM = """\
[  3] 1.0-2.0 sec 1.15 MBytes 9.65 Mbits/sec 4
[  4] 1.0-2.0 sec 1.25 MBytes 10.5 Mbits/sec 6
"""


def test_iperf2_tcp_parser_prefers_last_aggregate_summary():
    assert parse_iperf_tcp(IPERF_TCP_WITH_SUM) == (20.2, 10)


def test_iperf2_tcp_parser_sums_latest_stream_reports_without_sum_line():
    assert parse_iperf_tcp(IPERF_TCP_PER_STREAM) == (20.15, 10)


def test_ss_parser_sums_tcp_socket_retransmissions():
    output = """\
ESTAB 0 0 10.0.10.1:41000 10.0.2.1:5201
 cubic wscale:7,7 rto:204 rtt:0.412/0.021 retrans:0/4
ESTAB 0 0 10.0.10.1:41001 10.0.2.1:5201
 cubic wscale:7,7 rto:204 rtt:0.512/0.032 retrans:0/6
"""
    assert parse_ss_tcp_retransmissions(output) == 10
    assert parse_ss_tcp_retransmissions("no matching sockets") is None


def test_ping_parser_returns_individual_rtt_samples():
    output = """\
64 bytes from 10.0.0.2: icmp_seq=1 ttl=64 time=1.25 ms
64 bytes from 10.0.0.2: icmp_seq=2 ttl=64 time<1 ms
"""
    assert parse_ping_samples(output) == [1.25, 1.0]


def test_live_tcp_request_validates_parallelism_and_window_size():
    request = LiveTrafficRequest(traffic=[], protocol="TCP", parallelStreams=4, windowSize="256K")
    assert request.protocol == "TCP"
    assert request.parallelStreams == 4
    assert request.windowSize == "256K"

    with pytest.raises(ValidationError):
        LiveTrafficRequest(traffic=[], protocol="TCP", parallelStreams=0, windowSize="256K")
    with pytest.raises(ValidationError):
        LiveTrafficRequest(traffic=[], protocol="TCP", parallelStreams=4, windowSize="256K; rm -rf /")


def test_twin_request_accepts_both_registered_protocols():
    assert TwinRequest(flows=[], protocol="UDP").protocol == "UDP"
    assert TwinRequest(flows=[], protocol="TCP", parallelStreams=4, windowSize="256K").protocol == "TCP"
    with pytest.raises(ValidationError):
        TwinRequest(flows=[], protocol="ICMP")
