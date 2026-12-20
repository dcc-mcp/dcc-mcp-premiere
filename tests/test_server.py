from unittest import mock

from adobe.runtime import BrokerHandle
from dcc_mcp_core import DccServerOptions

from dcc_mcp_premiere.config import PremiereConfig
from dcc_mcp_premiere.runtime import PremiereStatus
from dcc_mcp_premiere.server import PremiereMcpServer


def test_server_uses_host_rpc_for_readiness_and_owned_broker_lifecycle():
    broker = BrokerHandle("http://127.0.0.1:47391", "token")
    broker.stop = mock.Mock()
    broker_factory = mock.Mock(return_value=broker)
    readiness_probe = mock.Mock(
        return_value=PremiereStatus(True, version="25.6.0", target="default")
    )
    server = PremiereMcpServer(
        gateway_port=0,
        config=PremiereConfig(
            token="token",
            dcc_pid=24680,
            broker_path="C:/tools/adobepy.exe",
            timeout=1.0,
            poll_interval=60.0,
        ),
        broker_factory=broker_factory,
        readiness_probe=readiness_probe,
    )
    server.update_gateway_metadata = mock.Mock()

    with mock.patch("dcc_mcp_premiere.server.DccServerBase.start", return_value=object()):
        server.start(install_atexit_hook=False)

    assert server.bridge_status.ready is True
    assert server._readiness.probe.report()["dcc"] is True
    server.update_gateway_metadata.assert_called_once_with(scene="bridge_ready", version="25.6.0")
    broker_factory.assert_called_once_with(
        broker_url=None,
        token="token",
        broker_path="C:/tools/adobepy.exe",
        timeout=1.0,
    )

    with mock.patch("dcc_mcp_premiere.server.DccServerBase.stop"):
        server.stop()
    broker.stop.assert_called_once_with()


def test_server_rolls_back_broker_when_base_start_fails():
    broker = BrokerHandle("http://127.0.0.1:47391", "token")
    broker.stop = mock.Mock()
    server = PremiereMcpServer(
        gateway_port=0,
        config=PremiereConfig(token="token", dcc_pid=24680, timeout=1.0, poll_interval=60.0),
        broker_factory=mock.Mock(return_value=broker),
        readiness_probe=mock.Mock(return_value=PremiereStatus(False, "offline")),
    )

    with mock.patch(
        "dcc_mcp_premiere.server.DccServerBase.start", side_effect=RuntimeError("bind failed")
    ):
        try:
            server.start(install_atexit_hook=False)
        except RuntimeError as error:
            assert str(error) == "bind failed"
        else:
            raise AssertionError("start should have failed")

    broker.stop.assert_called_once_with()
    assert server.broker is None


def test_server_refuses_implicit_development_token():
    broker_factory = mock.Mock()
    server = PremiereMcpServer(
        gateway_port=0,
        config=PremiereConfig(token=None, dcc_pid=24680, timeout=1.0, poll_interval=60.0),
        broker_factory=broker_factory,
    )

    with mock.patch("dcc_mcp_premiere.server.DccServerBase.start"):
        try:
            server.start(install_atexit_hook=False)
        except RuntimeError as error:
            assert str(error) == "ADOBEPY_TOKEN must be configured in the environment"
        else:
            raise AssertionError("server should fail closed without an operator token")

    broker_factory.assert_not_called()


def test_server_passes_persistent_execution_bridge_before_skill_loading():
    with mock.patch(
        "dcc_mcp_premiere.server.DccServerOptions.from_env",
        wraps=DccServerOptions.from_env,
    ) as options_factory:
        server = PremiereMcpServer(
            gateway_port=0,
            config=PremiereConfig(token="token", dcc_pid=24680, timeout=1.0, poll_interval=60.0),
        )

    options_factory.assert_called_once()
    assert options_factory.call_args.kwargs["execution_bridge"] is server._execution_bridge
    assert options_factory.call_args.kwargs["dcc_pid"] == 24680
    assert server.dcc_pid == 24680


def test_server_fails_closed_without_real_host_binding():
    try:
        PremiereMcpServer(config=PremiereConfig(token="token"))
    except RuntimeError as error:
        assert str(error) == (
            "DCC_MCP_PREMIERE_DCC_PID must identify the running Premiere process; "
            "ui-control is disabled without an explicit host binding"
        )
    else:
        raise AssertionError("server should refuse an unbound ui-control runtime")


def test_server_registers_and_loads_ui_control_with_bound_host():
    server = PremiereMcpServer(
        config=PremiereConfig(token="token", dcc_pid=24680, poll_interval=60.0)
    )

    server.run_registration()

    assert server.load_skill("ui-control") is True
    assert server.dcc_pid == 24680
