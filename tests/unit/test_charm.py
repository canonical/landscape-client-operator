# See LICENSE file for licensing details.
#
# Learn more about testing at: https://juju.is/docs/sdk/testing
import base64
import configparser
import os
import unittest
from unittest import mock

from charms.operator_libs_linux.v0 import apt
from ops.model import ActiveStatus, BlockedStatus
from ops.testing import Harness

import charm
from charm import (
    CERT_FILE,
    CLIENT_CONFIG_CMD,
    ClientCharmError,
    create_client_config,
    get_additional_client_configuration,
    get_modified_env_vars,
    LandscapeClientCharm,
    merge_client_config,
    SSL_CA_CERT_FILE,
)


class TestCharm(unittest.TestCase):
    def setUp(self):
        self.harness = Harness(LandscapeClientCharm)
        self.addCleanup(self.harness.cleanup)

        self.process_mock = mock.patch("charm.process_helper").start()
        self.apt_mock = mock.patch("charm.apt.add_package").start()
        self.from_installed_package_mock = mock.patch(
            "charm.apt.DebianPackage.from_installed_package"
        ).start()
        self.open_mock = mock.patch("builtins.open").start()
        self.open_mock.side_effect = mock.mock_open(read_data="[client]")

    def test_install(self):
        self.harness.begin_with_initial_hooks()
        self.apt_mock.assert_called_once_with("landscape-client")

    def test_install_error(self):
        self.apt_mock.side_effect = Exception
        self.from_installed_package_mock.side_effect = apt.PackageNotFoundError
        self.harness.begin_with_initial_hooks()
        self.harness.update_config()
        status = self.harness.charm.unit.status
        self.assertEqual(status.message, "Failed to install client!")
        self.assertIsInstance(status, BlockedStatus)

    @mock.patch("charm.merge_client_config")
    @mock.patch("charm.LandscapeClientCharm.is_registered", return_value=False)
    def test_run(self, is_registered_mock, merge_client_config_mock):
        """Test args get passed correctly to landscape-config and registers"""
        self.harness.begin()
        self.harness.update_config({"computer-title": "hello1"})
        self.assertIn(
            ("computer_title", "hello1"),
            merge_client_config_mock.call_args.args[1].items(),
        )
        self.process_mock.assert_called_once_with([CLIENT_CONFIG_CMD, "--silent"])
        status = self.harness.charm.unit.status
        self.assertEqual(status.message, "Client registered!")
        self.assertIsInstance(status, ActiveStatus)

    @mock.patch("charm.LandscapeClientCharm.is_registered", return_value=True)
    def test_restart_if_registered(self, is_registered_mock):
        """Restart client if it's registered"""
        self.harness.begin()
        self.harness.update_config({})
        self.process_mock.assert_called_once_with(["systemctl", "restart", "landscape-client"])

    def test_ppa_added(self):
        self.harness.begin()
        self.harness.update_config({"ppa": "ppa"})
        env_variables = os.environ.copy()
        self.process_mock.assert_any_call(
            ["add-apt-repository", "-y", "ppa"],
            env=env_variables,
        )

    def test_ppa_error(self):
        self.harness.begin()
        self.process_mock.return_value = False
        self.harness.update_config({"ppa": "ppa"})
        status = self.harness.charm.unit.status
        self.assertEqual(status.message, "Failed to add PPA!")
        self.assertIsInstance(status, BlockedStatus)

    @mock.patch.dict(
        os.environ,
        {
            "JUJU_CHARM_HTTP_PROXY": "http://proxy.test:3128",
            "JUJU_CHARM_HTTPS_PROXY": "http://proxy-https.test:3128",
        },
    )
    def test_ppa_added_with_proxy(self):
        self.harness.begin()
        self.harness.update_config({"ppa": "ppa"})
        env_variables = os.environ.copy()
        env_variables["http_proxy"] = "http://proxy.test:3128"
        env_variables["https_proxy"] = "http://proxy-https.test:3128"
        self.process_mock.assert_any_call(
            ["add-apt-repository", "-y", "ppa"],
            env=env_variables,
        )

    @mock.patch.dict(
        os.environ,
        {
            "JUJU_CHARM_HTTP_PROXY": "http://proxy.test:3128",
            "JUJU_CHARM_HTTPS_PROXY": "http://proxy-https.test:3128",
        },
    )
    def test_ppa_added_with_proxy_override(self):
        self.harness.begin()
        self.harness.update_config(
            {
                "ppa": "ppa",
                "http-proxy": "http://override-proxy.test:3128",
                "https-proxy": "http://override-proxy-https.test:3128",
            }
        )
        env_variables = os.environ.copy()
        env_variables["http_proxy"] = "http://override-proxy.test:3128"
        env_variables["https_proxy"] = "http://override-proxy-https.test:3128"
        self.process_mock.assert_any_call(
            ["add-apt-repository", "-y", "ppa"],
            env=env_variables,
        )

    @mock.patch("charm.merge_client_config")
    def test_ppa_not_in_args(self, merge_client_config_mock):
        """Test that the ppa arg does not end up in the landscape config"""
        self.harness.begin()
        self.harness.update_config({"ppa": "testppa"})
        self.assertNotIn("ppa", merge_client_config_mock.call_args.args[1])

    @mock.patch("charm.merge_client_config")
    def test_ssl_cert(self, merge_client_config_mock):
        """Test that the base64 encoded ssl cert gets written successfully"""

        self.harness.begin()

        data = b"hello"

        data_b64 = "base64:" + base64.b64encode(data).decode()
        with self.assertLogs("charm", level="WARNING") as logs:
            self.harness.update_config({"ssl-public-key": data_b64})

        self.assertIn("ssl-public-key option is deprecated", logs.output[0])
        self.assertIn("Use ssl-ca instead", logs.output[0])
        self.open_mock().write.assert_called_once_with(data)

    @mock.patch("charm.merge_client_config")
    @mock.patch("charm.ssl_ca_supported", return_value=True)
    def test_ssl_ca_and_ssl_public_key_use_separate_files(
        self, _supported, merge_client_config_mock
    ):
        self.harness.begin()

        with self.assertLogs("charm", level="WARNING") as logs:
            self.harness.update_config(
                {
                    "ssl-ca": "base64:" + base64.b64encode(b"new").decode(),
                    "ssl-public-key": "base64:" + base64.b64encode(b"old").decode(),
                }
            )

        self.assertEqual(len(logs.output), 1)
        self.assertIn("The client uses ssl-ca and ignores ssl-public-key", logs.output[0])
        client_config = merge_client_config_mock.call_args.args[1]
        self.assertEqual(client_config["ssl_ca"], SSL_CA_CERT_FILE)
        self.assertEqual(client_config["ssl_public_key"], CERT_FILE)
        self.open_mock.assert_any_call(SSL_CA_CERT_FILE, "wb")
        self.open_mock.assert_any_call(CERT_FILE, "wb")
        self.open_mock().write.assert_has_calls([mock.call(b"new"), mock.call(b"old")])

    def test_ssl_cert_invalid_file(self):
        self.harness.begin()
        self.harness.update_config({"ssl-public-key": "/path/to/nowhere"})
        status = self.harness.charm.unit.status
        self.assertEqual(
            status.message,
            "Certificate does not exist! If using an inline value, add the 'base64:' prefix.",
        )
        self.assertIsInstance(status, BlockedStatus)

    @mock.patch("charm.merge_client_config")
    @mock.patch("charm.ssl_ca_supported", return_value=False)
    def test_ssl_ca_unsupported_client_blocked(self, _supported, merge_client_config_mock):
        """An ssl-ca config with a client that lacks support blocks the unit."""
        self.harness.begin()
        self.harness.update_config({"ssl-ca": "/etc/landscape/server.pem"})
        status = self.harness.charm.unit.status
        self.assertIn("does not support ssl-ca", status.message)
        self.assertIsInstance(status, BlockedStatus)
        merge_client_config_mock.assert_not_called()

    @mock.patch("charm.merge_client_config")
    @mock.patch("charm.ssl_ca_supported", return_value=False)
    def test_ssl_ca_from_additional_config_unsupported_client_blocked(
        self, _supported, merge_client_config_mock
    ):
        self.harness.begin()
        self.harness.update_config(
            {"additional-client-configuration": "[client]\nssl_ca = /etc/landscape/server.pem"}
        )
        status = self.harness.charm.unit.status
        self.assertIn("does not support ssl-ca", status.message)
        self.assertIsInstance(status, BlockedStatus)
        merge_client_config_mock.assert_not_called()

    @mock.patch("charm.merge_client_config")
    @mock.patch("charm.ssl_ca_supported", return_value=True)
    def test_ssl_ca_supported_client_configures(self, _supported, merge_client_config_mock):
        self.harness.begin()
        self.harness.update_config({"ssl-ca": "base64:" + base64.b64encode(b"cert").decode()})
        merge_client_config_mock.assert_called_once()

    @mock.patch("charm.merge_client_config")
    @mock.patch("charm.ssl_ca_supported", return_value=True)
    def test_ssl_ca_invalid_base64_blocked(self, _supported, merge_client_config_mock):
        """Invalid base64 blocks the unit instead of crashing the hook"""
        self.harness.begin()
        self.harness.update_config({"ssl-ca": "base64:not-valid-base64!!!"})
        status = self.harness.charm.unit.status
        self.assertEqual(status.message, "Invalid base64 certificate!")
        self.assertIsInstance(status, BlockedStatus)
        merge_client_config_mock.assert_not_called()

    @mock.patch("charm.merge_client_config")
    @mock.patch("charm.ssl_ca_supported", return_value=True)
    def test_ssl_ca_non_ascii_base64_blocked(self, _supported, merge_client_config_mock):
        """Non-ASCII input raises ValueError, which must also block the unit"""
        self.harness.begin()
        self.harness.update_config({"ssl-ca": "base64:Y2VydA==é"})
        status = self.harness.charm.unit.status
        self.assertEqual(status.message, "Invalid base64 certificate!")
        self.assertIsInstance(status, BlockedStatus)
        merge_client_config_mock.assert_not_called()

    @mock.patch("charm.merge_client_config")
    @mock.patch("charm.ssl_ca_supported", return_value=True)
    def test_ssl_ca_multiline_base64_decoded(self, _supported, merge_client_config_mock):
        """Whitespace inside a base64: payload is ignored (multi-line values)"""
        self.harness.begin()
        data = base64.b64encode(b"cert").decode()
        multiline = "base64:" + data[:4] + "\n" + data[4:]
        self.harness.update_config({"ssl-ca": multiline})
        self.open_mock().write.assert_any_call(b"cert")

    @mock.patch("charm.merge_client_config")
    @mock.patch("charm.ssl_ca_supported", return_value=True)
    def test_ssl_ca_unprefixed_base64_rejected(self, _supported, merge_client_config_mock):
        """Inline base64 without the base64: prefix is treated as a file path"""
        self.harness.begin()
        self.harness.update_config({"ssl-ca": base64.b64encode(b"cert").decode()})
        status = self.harness.charm.unit.status
        self.assertEqual(
            status.message,
            "Certificate does not exist! If using an inline value, add the 'base64:' prefix.",
        )
        self.assertIsInstance(status, BlockedStatus)
        merge_client_config_mock.assert_not_called()

    def test_relation_broken(self):
        self.harness.begin()
        rel_id = self.harness.add_relation("container", "ubuntu")
        self.harness.add_relation_unit(rel_id, "ubuntu/0")
        self.harness.remove_relation_unit(rel_id, "ubuntu/0")
        self.process_mock.assert_called_once_with([CLIENT_CONFIG_CMD, "--silent", "--disable"])

    def test_action_upgrade(self):
        self.harness.begin()
        self.harness.charm.unit.status = ActiveStatus("Active")
        event = mock.Mock()
        with mock.patch("charm.apt") as apt_mock:
            pkg_mock = mock.Mock()
            apt_mock.DebianPackage.from_apt_cache.return_value = pkg_mock
            self.harness.charm._upgrade(event)

        self.assertEqual(apt_mock.DebianPackage.from_apt_cache.call_count, 1)
        self.assertEqual(pkg_mock.ensure.call_count, 1)

    def test_action_register(self):
        self.harness.begin()
        self.harness.charm.unit.status = ActiveStatus("Active")
        event = mock.Mock()
        self.harness.charm._register(event)
        self.process_mock.assert_called_once_with([CLIENT_CONFIG_CMD, "--silent"])

    @mock.patch("charm.os")
    def test_disable_unattended_upgrades(self, remove_mock):
        """apt configuration is changed to disable unattended-upgrades if this
        config is `True`. If the config is changed again to `False`, the
        config override is deleted.
        """

        self.harness.begin()
        self.harness.charm.add_ppa = mock.Mock()
        self.harness.charm.run_landscape_client = mock.Mock()
        self.harness.update_config({"disable-unattended-upgrades": True})

        self.open_mock.assert_called_once_with(charm.APT_CONF_OVERRIDE, "w")

        self.harness.update_config({"disable-unattended-upgrades": False})

        remove_mock.remove.assert_called_once_with(charm.APT_CONF_OVERRIDE)

    def test_update_config(self):
        """
        Test that update config writes a new value and doesn't change previous ones
        """
        self.open_mock.side_effect = mock.mock_open(read_data="[client]\naccount_name = onward")
        self.harness.begin()
        self.harness.update_config({"ping-url": "url"})
        text = "".join([call.args[0] for call in self.open_mock().write.mock_calls])
        self.assertIn("account_name = onward", text)
        self.assertIn("ping_url = url", text)

    @mock.patch("charm.sys.path", new=["/usr/bin", "/hello/path", "/another/path"])
    @mock.patch("charm.os.environ", new={"PYTHONPATH": "/initial/path"})
    def test_get_modified_env_vars(self):
        """
        Test that paths not having juju in them are kept the same
        """
        result = get_modified_env_vars()
        expected_paths = "/usr/bin:/hello/path:/another/path"
        self.assertEqual(result["PYTHONPATH"], expected_paths)
        self.assertNotEqual(result, os.environ)
        self.assertIn("PYTHONPATH", result)

    @mock.patch("charm.sys.path", new=["/usr/bin", "/juju/path", "/another/path"])
    @mock.patch("charm.os.environ", new={"PYTHONPATH": "/initial/path"})
    def test_juju_path_removed(self):
        result = get_modified_env_vars()
        expected_paths = "/usr/bin:/another/path"
        self.assertEqual(result["PYTHONPATH"], expected_paths)
        self.assertNotEqual(result, os.environ)
        self.assertIn("PYTHONPATH", result)

    @mock.patch("charm.merge_client_config")
    def test_additional_config(self, merge_client_config_mock):
        """
        Arbitrary configuration can be provided in a `additional_config`
        field, and it is merged into to the `client.conf`
        """
        self.harness.begin()
        self.harness.update_config(
            {
                "computer-title": "hello1",
                "additional-client-configuration": "[client]\nsomekey = someval",
            }
        )
        client_config = merge_client_config_mock.call_args.args[1].items()

        self.assertIn(("computer_title", "hello1"), client_config)
        self.assertIn(("somekey", "someval"), client_config)

    @mock.patch("charm.merge_client_config")
    def test_empty_additional_config(self, merge_client_config_mock):
        """
        Empty additional configuration has no effect.
        """
        self.harness.begin()
        self.harness.update_config(
            {
                "computer-title": "hello1",
                "additional-client-configuration": "",
            }
        )
        client_config = merge_client_config_mock.call_args.args[1].items()

        self.assertIn(("computer_title", "hello1"), client_config)


class TestCreateClientConfig(unittest.TestCase):
    def test_additional_config_merged(self):
        """
        Non-conflicting additional configuration is merged.
        """
        juju_config = {
            "account-name": "accountname",
            "additional-client-configuration": "[client]\nping_interval = 60",
        }
        expected = {
            "account_name": "accountname",
            "ping_interval": "60",
            "computer_title": "computer_title",
        }
        self.assertEqual(
            expected,
            create_client_config(juju_config, default_computer_title="computer_title"),
        )

    def test_additional_config_prioritized_over_explicit_config(self):
        """
        Keys in `additional_config` are merged on top of identical keys
        provided by explicit config.
        """
        juju_config = {
            "account-name": "accountname",
            "additional-client-configuration": "[client]\naccount_name = myadditionalaccount",
        }
        expected = {
            "account_name": "myadditionalaccount",
            "computer_title": "computer_title",
        }
        self.assertEqual(
            expected,
            create_client_config(juju_config, default_computer_title="computer_title"),
        )

    @mock.patch.dict(
        os.environ,
        {
            "JUJU_CHARM_HTTP_PROXY": "http://egress.test:3128",
            "JUJU_CHARM_HTTPS_PROXY": "http://egress-https.test:3128",
        },
    )
    def test_juju_model_proxy_used(self):
        """
        The model's juju-http(s)-proxy settings are used when the charm's
        proxy options are unset.
        """
        expected = {
            "http_proxy": "http://egress.test:3128",
            "https_proxy": "http://egress-https.test:3128",
            "computer_title": "computer_title",
        }
        self.assertEqual(
            expected,
            create_client_config({}, default_computer_title="computer_title"),
        )

    @mock.patch.dict(
        os.environ,
        {
            "JUJU_CHARM_HTTP_PROXY": "http://egress.test:3128",
            "JUJU_CHARM_HTTPS_PROXY": "http://egress-https.test:3128",
        },
    )
    def test_charm_proxy_prioritized_over_juju_model_proxy(self):
        """
        The charm's http-proxy/https-proxy options override the model's
        juju-http(s)-proxy settings, including an explicitly empty value.
        """
        juju_config = {
            "http-proxy": "http://override.test:3128",
            "https-proxy": "",
        }
        expected = {
            "http_proxy": "http://override.test:3128",
            "https_proxy": "",
            "computer_title": "computer_title",
        }
        self.assertEqual(
            expected,
            create_client_config(juju_config, default_computer_title="computer_title"),
        )

    @mock.patch.dict(
        os.environ,
        {"JUJU_CHARM_HTTP_PROXY": "http://egress.test:3128"},
    )
    def test_unset_charm_proxy_falls_back_to_juju_model_proxy(self):
        """A charm proxy option that is None falls back to the model's setting."""
        expected = {
            "http_proxy": "http://egress.test:3128",
            "computer_title": "computer_title",
        }
        self.assertEqual(
            expected,
            create_client_config({"http-proxy": None}, default_computer_title="computer_title"),
        )

    @mock.patch.dict(
        os.environ,
        {"JUJU_CHARM_HTTP_PROXY": "http://egress.test:3128", "JUJU_CHARM_HTTPS_PROXY": ""},
    )
    def test_empty_juju_model_proxy_ignored(self):
        """
        Empty juju-*-proxy model settings are not added to the client config.
        """
        expected = {
            "http_proxy": "http://egress.test:3128",
            "computer_title": "computer_title",
        }
        self.assertEqual(
            expected,
            create_client_config({}, default_computer_title="computer_title"),
        )

    @mock.patch("charm.os.path.isfile", return_value=True)
    def test_deprecated_ssl_public_key_warns_with_additional_config(self, _isfile):
        cases = (
            (
                {"additional-client-configuration": "[client]\nssl_public_key = /additional.crt"},
                "/additional.crt",
            ),
            (
                {
                    "ssl-public-key": "/direct.crt",
                    "additional-client-configuration": (
                        "[client]\nssl_public_key = /additional.crt"
                    ),
                },
                "/additional.crt",
            ),
            (
                {
                    "ssl-public-key": "/direct.crt",
                    "additional-client-configuration": "[client]\nssl_public_key = ",
                },
                "",
            ),
        )
        for juju_config, expected in cases:
            with self.subTest(juju_config=juju_config):
                with self.assertLogs("charm", level="WARNING") as logs:
                    client_config = create_client_config(juju_config, "title")
                self.assertEqual(len(logs.output), 1)
                self.assertIn("ssl-public-key option is deprecated", logs.output[0])
                self.assertEqual(client_config["ssl_public_key"], expected)

    @mock.patch("charm.os.path.isfile", return_value=True)
    def test_ssl_file_path_whitespace_preserved(self, isfile_mock):
        """Whitespace in certificate file paths is preserved unchanged."""
        for juju_config, key in (
            ({"ssl-ca": "/etc/ssl/certs/company CA.pem"}, "ssl_ca"),
            ({"ssl-public-key": "/etc/ssl/certs/company CA.pem"}, "ssl_public_key"),
        ):
            with self.subTest(juju_config=juju_config):
                client_config = create_client_config(juju_config, "title")
                self.assertEqual(client_config[key], "/etc/ssl/certs/company CA.pem")
                isfile_mock.assert_any_call("/etc/ssl/certs/company CA.pem")

    @mock.patch("charm.os.path.isfile", return_value=True)
    def test_ssl_ca_without_ssl_public_key_does_not_warn(self, _isfile):
        for juju_config in (
            {"ssl-ca": "/direct.crt"},
            {"additional-client-configuration": "[client]\nssl_ca = /additional.crt"},
        ):
            with self.subTest(juju_config=juju_config):
                with mock.patch("charm.logger") as logger_mock:
                    client_config = create_client_config(juju_config, "title")
                logger_mock.warning.assert_not_called()
                self.assertNotIn("ssl_public_key", client_config)

    @mock.patch("charm.os.path.isfile", return_value=True)
    def test_ssl_public_key_ignored_warning_with_additional_config(self, _isfile):
        juju_config = {
            "ssl-public-key": "/old.crt",
            "additional-client-configuration": "[client]\nssl_ca = /new.crt",
        }
        with self.assertLogs("charm", level="WARNING") as logs:
            client_config = create_client_config(juju_config, "title")

        self.assertEqual(len(logs.output), 1)
        self.assertIn("The client uses ssl-ca and ignores ssl-public-key", logs.output[0])
        self.assertEqual(client_config["ssl_ca"], "/new.crt")
        self.assertEqual(client_config["ssl_public_key"], "/old.crt")

    @mock.patch("charm.logger")
    def test_unset_ssl_public_key_does_not_warn(self, logger_mock):
        for juju_config in (
            {},
            {"ssl-public-key": None},
            {"ssl-public-key": ""},
            {"additional-client-configuration": "[client]\nssl_public_key = "},
        ):
            with self.subTest(juju_config=juju_config):
                create_client_config(juju_config, "title")
        logger_mock.warning.assert_not_called()


class TestSslCaSupported(unittest.TestCase):
    @mock.patch("charm.subprocess.run")
    def test_supported(self, run_mock):
        run_mock.return_value = mock.Mock(stdout="--ssl-ca SSL_CA  help", stderr="")
        self.assertTrue(charm.ssl_ca_supported())

    @mock.patch("charm.subprocess.run")
    def test_unsupported(self, run_mock):
        run_mock.return_value = mock.Mock(stdout="usage: landscape-config", stderr="")
        self.assertFalse(charm.ssl_ca_supported())

    @mock.patch("charm.subprocess.run", side_effect=OSError)
    def test_missing_binary(self, _run_mock):
        self.assertFalse(charm.ssl_ca_supported())


class TestGetAddtionalClientConfiguration(unittest.TestCase):
    def test_empty_additional_config(self):
        """
        An empty [client] section produces an empty dict
        """
        juju_config = {"additional-client-configuration": "[client]"}
        self.assertEqual({}, get_additional_client_configuration(juju_config))

    def test_multiple_keys(self):
        """
        Multiple key/values can be specified in additional-client-configuration
        """
        juju_config = {
            "additional-client-configuration": (
                "[client]\nsomevalue = somekey\nanother_value = another_key"
            )
        }
        expected = {"somevalue": "somekey", "another_value": "another_key"}
        self.assertEqual(expected, get_additional_client_configuration(juju_config))

    def test_malformed_additional_config(self):
        """
        A malformed additional config raises a `ClientCharmError` and includes the
        invalid configuration in the error message.

        The `additional-client-configuration` key must start with a [client] section.
        """
        invalid_configs = (
            {"additional-client-configuration": "[notclientsection]"},
            {"additional-client-configuration": "nakedkey"},
            {"additional-client-configuration": "globalkey = value"},
        )

        for invalid_config in invalid_configs:
            with self.assertRaises(ClientCharmError) as e:
                get_additional_client_configuration(invalid_config)
                self.assertIn(
                    invalid_config["additional-client-configuration"],
                    str(e),
                )

    def test_unknown_additional_config_key(self):
        """
        Additional config is not checked; it is passed as-is, including keys that are not
        meaningful to Landscape client.

        There is currently no schema validation for config.
        """
        juju_config = {"additional-client-configuration": "[client]\nsomevalue = somekey"}
        expected = {"somevalue": "somekey"}
        self.assertEqual(expected, get_additional_client_configuration(juju_config))


class TestMergeClientConfig(unittest.TestCase):
    def merge(self, initial_content, client_config):
        with mock.patch("builtins.open", mock.mock_open(read_data=initial_content)) as mocked:
            merge_client_config("client.conf", client_config)
        written = "".join(call.args[0] for call in mocked().write.mock_calls)
        config = configparser.ConfigParser()
        config.read_string(written)
        return dict(config["client"])

    def test_explicit_empty_proxy_clears_stale_value(self):
        """An explicitly empty proxy option clears a value from an earlier config."""
        merged = self.merge(
            "[client]\nhttp_proxy = http://proxy.test:3128\n"
            "url = https://landscape.test/message-system\n",
            {"http_proxy": "", "https_proxy": "", "url": None},
        )
        self.assertEqual("", merged["http_proxy"])
        self.assertEqual("", merged["https_proxy"])
        self.assertEqual("https://landscape.test/message-system", merged["url"])

    def test_unset_option_does_not_remove_existing_key(self):
        """Unset (None) options leave Landscape client's existing defaults alone."""
        merged = self.merge(
            "[client]\nlog_level = debug\nurl = https://landscape.test/message-system\n",
            {"log_level": None, "computer_title": "my-host"},
        )
        self.assertEqual("debug", merged["log_level"])
        self.assertEqual("https://landscape.test/message-system", merged["url"])
        self.assertEqual("my-host", merged["computer_title"])

    def test_explicit_falsey_values_are_written(self):
        """Explicitly configured 0 and False are written, like empty strings."""
        merged = self.merge(
            "[client]\nstagger_launch = 0.5\n",
            {"stagger_launch": 0, "disable_unattended_upgrades": False},
        )
        self.assertEqual("0", merged["stagger_launch"])
        self.assertEqual("False", merged["disable_unattended_upgrades"])
