"""Bid2X - hermetic unit tests for anonymous usage telemetry.

  Copyright 2025 Google LLC

  Licensed under the Apache License, Version 2.0 (the "License");
  you may not use this file except in compliance with the License.
  You may obtain a copy of the License at

      http://www.apache.org/licenses/LICENSE-2.0

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  Description:
  ------------

  Tests for bid2x_telemetry.py (Tadau based), its SA360/GTM and DV360 hooks
  in bid2x_gtm.py and main.py, and the telemetry question in install.sh.
  The tests are hermetic:

    * Most tests replace Tadau with a recording stand-in.  The tests that run
      the real Tadau library mock its HTTP call.  Sockets and DNS lookups are
      also blocked for the whole module, so no network request can be made.
    * Third-party packages imported by main.py (Google API client, gspread,
      pandas, ...) are replaced with lightweight stubs when they are not
      installed.  The tests that need the real Tadau library are skipped when
      it is not installed.

  The tests use absltest and parameterized from absl-py, which is pinned in
  requirements.txt.  Run them from the repository root with any of:

      python -m pytest tests
      python -m unittest discover -s tests -v
      python tests/test_bid2x_telemetry.py
"""

import contextlib
import functools
import importlib
import io
import json
import logging
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import threading
import types
from unittest import mock
import uuid

from absl.testing import absltest
from absl.testing import parameterized

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
  sys.path.insert(0, str(REPO_ROOT))

# pylint: disable=g-import-not-at-top,wrong-import-position
import bid2x_telemetry
import bid2x_var
# pylint: enable=g-import-not-at-top,wrong-import-position

# The real tadau package (None when it is not installed).
REAL_TADAU_MODULE = bid2x_telemetry.tadau

MEASUREMENT_ID = 'G-Z2TKLQZ79K'
API_SECRET = 'S7toNnNZQPWzViq44q_8gg'
# The collect URL as built by Tadau.
TADAU_URL = (
    'https://www.google-analytics.com/mp/collect'
    f'?api_secret={API_SECRET}&measurement_id={MEASUREMENT_ID}'
)
GTM_LABEL = 'bid2x_gtm_publish'
DV360_LABEL = 'bid2x_dv360_cb_update'
FIXED_DIMENSIONS = {
    'app': 'Bid2X',
    'is_agent_event': False,
    'non_personalized_ads': False,
}
INSTALL_SH = REPO_ROOT / 'install.sh'
PRIVACY_POLICY_URL = 'https://policies.google.com/privacy'

DV_ACTIONS = (
    'action_list_algos',
    'action_list_scripts',
    'action_create_algorithm',
    'action_update_spreadsheet',
    'action_remove_algorithm',
    'action_update_scripts',
    'action_test',
)

# Third-party modules imported (directly or indirectly) by main.py.
THIRD_PARTY_MODULES = (
    'functions_framework',
    'google.api_core.exceptions',
    'google.cloud.storage',
    'googleapiclient.discovery',
    'googleapiclient.errors',
    'googleapiclient.http',
    'gspread',
    'jsonpickle',
    'oauth2client.service_account',
    'pandas',
)


# ---------------------------------------------------------------------------
# Hermetic test infrastructure.
# ---------------------------------------------------------------------------
def _refuse_network(*unused_args, **unused_kwargs):
  raise RuntimeError('Network access is disabled in the Bid2X unit tests.')


_NETWORK_PATCHERS = (
    mock.patch.object(socket.socket, 'connect', _refuse_network),
    mock.patch.object(socket.socket, 'connect_ex', _refuse_network),
    mock.patch.object(socket, 'create_connection', _refuse_network),
    mock.patch.object(socket, 'getaddrinfo', _refuse_network),
)


def setUpModule():  # pylint: disable=invalid-name
  for patcher in _NETWORK_PATCHERS:
    patcher.start()


def tearDownModule():  # pylint: disable=invalid-name
  for patcher in _NETWORK_PATCHERS:
    patcher.stop()


class _StubModule(types.ModuleType):
  """Stand-in for a third-party module that is not installed.

  Attributes that are not explicitly defined resolve to MagicMocks, which is
  enough for module level aliases and type annotations.
  """

  def __getattr__(self, name):
    if name.startswith('__') and name.endswith('__'):
      raise AttributeError(name)
    value = mock.MagicMock(name=f'{self.__name__}.{name}')
    setattr(self, name, value)
    return value


def _ensure_module(module_name):
  """Imports a module, installing stubs for any missing package level."""
  try:
    importlib.import_module(module_name)
    return
  except ImportError:
    pass

  parts = module_name.split('.')
  for index in range(1, len(parts) + 1):
    name = '.'.join(parts[:index])
    try:
      importlib.import_module(name)
      continue
    except ImportError:
      pass
    stub = _StubModule(name)
    stub.__path__ = []  # Lets stub submodules be registered below it.
    if name == 'functions_framework':
      stub.cloud_event = lambda function: function
    sys.modules[name] = stub
    if index > 1:
      parent = sys.modules['.'.join(parts[:index - 1])]
      setattr(parent, parts[index - 1], stub)


def _install_third_party_stubs():
  for module_name in THIRD_PARTY_MODULES:
    _ensure_module(module_name)


def _snapshot_bid2x_var():
  return {
      name: value for name, value in vars(bid2x_var).items() if name.isupper()
  }


def _restore_bid2x_var(snapshot):
  for name, value in snapshot.items():
    setattr(bid2x_var, name, value)


def _import_app_modules():
  """Imports the Bid2X application modules with stubbed dependencies."""
  _install_third_party_stubs()
  return types.SimpleNamespace(
      application=importlib.import_module('bid2x_application'),
      auth=importlib.import_module('auth.bid2x_auth'),
      dv=importlib.import_module('bid2x_dv'),
      gtm=importlib.import_module('bid2x_gtm'),
      gtm_model=importlib.import_module('bid2x_gtm_model'),
      model=importlib.import_module('bid2x_model'),
      spreadsheet=importlib.import_module('bid2x_spreadsheet'),
  )


def _patch_gspread_service_account():
  """Patches gspread.service_account() (real or stubbed) with a fake client."""
  return mock.patch.object(
      importlib.import_module('gspread'),
      'service_account',
      return_value=mock.MagicMock(name='gspread_client'),
  )


def _fake_auth(modules):
  """Returns an autospecced Bid2xAuth whose authentication always succeeds."""
  auth = mock.create_autospec(modules.auth.Bid2xAuth, instance=True)
  auth.auth_dv_service.return_value = True
  auth.auth_gtm_service.return_value = True
  return auth


def _fake_sheet(modules):
  """Returns an autospecced Bid2xSpreadsheet."""
  return mock.create_autospec(
      modules.spreadsheet.Bid2xSpreadsheet, instance=True
  )


_MAIN_MODULE = None


def _import_main():
  """Imports main.py without parsing the test runner argv or auth files."""
  global _MAIN_MODULE
  if _MAIN_MODULE is None:
    _install_third_party_stubs()
    snapshot = _snapshot_bid2x_var()
    try:
      with (
          mock.patch.object(sys, 'argv', ['main.py']),
          _patch_gspread_service_account(),
          contextlib.redirect_stdout(io.StringIO()),
      ):
        _MAIN_MODULE = importlib.import_module('main')
    finally:
      _restore_bid2x_var(snapshot)
  return _MAIN_MODULE


def _run_main(fake_app):
  """Runs main.main() against a fake application object."""
  main = _import_main()
  with (
      mock.patch.object(main, 'app', fake_app),
      contextlib.redirect_stdout(io.StringIO()),
  ):
    return main.main(['main.py'])


def _join_telemetry_threads():
  """Waits for the telemetry worker threads that a test left running."""
  for thread in threading.enumerate():
    if thread.name == 'bid2x-telemetry':
      thread.join(10)


class _FakeTadau:
  """Stand-in for tadau.Tadau that records its use and never sends anything.

  Attributes:
    kwargs: The keyword arguments the instance was created with.
    sent_events: The events passed to send_events().
  """

  def __init__(self, test, **kwargs):
    """Initializes the instance and registers it in test.tadau_instances.

    Args:
      test: The running TelemetryTestCase.
      **kwargs: The keyword arguments passed to tadau.Tadau().
    """
    self._test = test
    self.kwargs = kwargs
    self.sent_events = []
    test.tadau_instances.append(self)

  def send_events(self, events):
    """Calls test.tadau_side_effect (if set) and records the events."""
    if self._test.tadau_side_effect is not None:
      self._test.tadau_side_effect()
    self.sent_events.extend(events)


class TelemetryTestCase(parameterized.TestCase):
  """Isolates env vars and bid2x_var globals and records Tadau usage.

  Tadau is replaced with a _FakeTadau that never sends anything.  Set
  tadau_side_effect to a callable to make send_events() raise or block.
  """

  def setUp(self):
    super().setUp()
    self.enter_context(mock.patch.dict(os.environ))
    os.environ.pop(bid2x_telemetry.OPT_IN_ENV_VAR, None)

    self.addCleanup(_restore_bid2x_var, _snapshot_bid2x_var())

    self.tadau_instances = []
    self.tadau_side_effect = None
    fake_tadau_module = types.SimpleNamespace(
        Tadau=functools.partial(_FakeTadau, self)
    )
    self.enter_context(
        mock.patch.object(bid2x_telemetry, 'tadau', fake_tadau_module)
    )

  def opt_in(self):
    """Simulates a user who answered True to the install.sh question."""
    os.environ[bid2x_telemetry.OPT_IN_ENV_VAR] = 'true'

  def assert_no_event_sent(self):
    self.assertEmpty(self.tadau_instances)

  def assert_single_event(self, label, expected_product_accounts):
    """Asserts that exactly one SOLUTION_USAGE event was sent with Tadau.

    Args:
      label: The expected event label.
      expected_product_accounts: The expected product account ID parameters.

    Returns:
      The event passed to Tadau.send_events().
    """
    self.assertLen(self.tadau_instances, 1)
    tadau = self.tadau_instances[0]
    self.assertEqual(
        tadau.kwargs,
        {
            'api_secret': API_SECRET,
            'measurement_id': MEASUREMENT_ID,
            'opt_in': True,
            'fixed_dimensions': FIXED_DIMENSIONS,
        },
    )
    self.assertIs(tadau.kwargs['opt_in'], True)
    self.assertIs(tadau.kwargs['fixed_dimensions']['is_agent_event'], False)
    self.assertIs(
        tadau.kwargs['fixed_dimensions']['non_personalized_ads'], False
    )

    self.assertLen(tadau.sent_events, 1)
    event = dict(tadau.sent_events[0])
    self.assertEqual(uuid.UUID(event.pop('client_id')).version, 4)
    self.assertEqual(uuid.UUID(event.pop('external_event_id')).version, 4)
    expected_event = {'name': 'SOLUTION_USAGE', 'label': label}
    expected_event.update(expected_product_accounts)
    self.assertEqual(event, expected_event)
    return tadau.sent_events[0]


# ---------------------------------------------------------------------------
# bid2x_telemetry module.
# ---------------------------------------------------------------------------
class IsTelemetryEnabledTest(TelemetryTestCase):
  """Tests the opt-in that install.sh passes to the Cloud Run Jobs."""

  def test_disabled_by_default(self):
    self.assertFalse(bid2x_telemetry.is_telemetry_enabled())

  @parameterized.parameters('true', 'TRUE', ' True ', '1', 'yes')
  def test_enabled_only_by_an_explicit_opt_in(self, value):
    os.environ[bid2x_telemetry.OPT_IN_ENV_VAR] = value
    self.assertTrue(bid2x_telemetry.is_telemetry_enabled())

  @parameterized.parameters('false', 'False', '0', 'no', '', 'maybe')
  def test_any_other_value_keeps_it_disabled(self, value):
    os.environ[bid2x_telemetry.OPT_IN_ENV_VAR] = value
    self.assertFalse(bid2x_telemetry.is_telemetry_enabled())


class SendSolutionUsageTest(TelemetryTestCase):
  """Tests send_solution_usage() with a recording stand-in for Tadau."""

  def test_default_is_opted_out_and_tadau_is_never_called(self):
    self.assertFalse(
        bid2x_telemetry.send_solution_usage(
            GTM_LABEL, container_ids=['GTM-ABC1234']
        )
    )
    self.assert_no_event_sent()

  def test_explicit_opt_out_sends_nothing(self):
    os.environ[bid2x_telemetry.OPT_IN_ENV_VAR] = 'false'
    self.assertFalse(
        bid2x_telemetry.send_solution_usage(
            GTM_LABEL, container_ids=['GTM-ABC1234']
        )
    )
    self.assert_no_event_sent()

  def test_opted_in_gtm_event(self):
    self.opt_in()
    self.assertTrue(
        bid2x_telemetry.send_solution_usage(
            GTM_LABEL, container_ids=['GTM-ABC1234']
        )
    )
    self.assert_single_event(GTM_LABEL, {'th_container_id': 'GTM-ABC1234'})

  def test_opted_in_dv360_event(self):
    self.opt_in()
    self.assertTrue(
        bid2x_telemetry.send_solution_usage(
            DV360_LABEL,
            dv360_advertiser_ids=['2222222', 3333333, '2222222'],
            dv360_partner_id=999999,
        )
    )
    self.assert_single_event(
        DV360_LABEL,
        {
            'th_dv360_advertiser_id': '2222222,3333333',
            'th_dv360_partner_id': '999999',
        },
    )

  def test_new_tadau_instance_and_dimensions_for_every_event(self):
    """Each event gets a new Tadau instance, dimensions dict and random IDs."""
    self.opt_in()
    bid2x_telemetry.send_solution_usage(GTM_LABEL, container_ids=['GTM-A'])
    bid2x_telemetry.send_solution_usage(GTM_LABEL, container_ids=['GTM-B'])
    self.assertLen(self.tadau_instances, 2)
    first, second = self.tadau_instances[0], self.tadau_instances[1]
    self.assertIsNot(
        first.kwargs['fixed_dimensions'], second.kwargs['fixed_dimensions']
    )
    self.assertNotEqual(
        first.sent_events[0]['client_id'], second.sent_events[0]['client_id']
    )
    self.assertNotEqual(
        first.sent_events[0]['external_event_id'],
        second.sent_events[0]['external_event_id'],
    )

  def test_ids_are_deduplicated_and_comma_joined(self):
    self.opt_in()
    bid2x_telemetry.send_solution_usage(
        GTM_LABEL, container_ids=['GTM-A', 'GTM-B', 'GTM-A', ' GTM-B ', '']
    )
    self.assert_single_event(GTM_LABEL, {'th_container_id': 'GTM-A,GTM-B'})

  def test_single_string_id_is_not_split_into_characters(self):
    self.opt_in()
    bid2x_telemetry.send_solution_usage(
        GTM_LABEL, container_ids='GTM-ABC1234'
    )
    self.assert_single_event(GTM_LABEL, {'th_container_id': 'GTM-ABC1234'})

  def test_no_product_account_ids_sends_nothing(self):
    self.opt_in()
    self.assertFalse(bid2x_telemetry.send_solution_usage(GTM_LABEL))
    self.assertFalse(
        bid2x_telemetry.send_solution_usage(
            DV360_LABEL, dv360_advertiser_ids=['0', ''], dv360_partner_id=0
        )
    )
    self.assert_no_event_sent()

  def test_unsafe_values_are_never_sent(self):
    self.opt_in()
    bid2x_telemetry.send_solution_usage(
        GTM_LABEL,
        container_ids=[
            'GTM-ABC1234',
            'someone@example.com',
            'https://docs.google.com/spreadsheets/d/abc/edit',
        ],
    )
    self.assert_single_event(GTM_LABEL, {'th_container_id': 'GTM-ABC1234'})

  def test_only_unsafe_values_sends_nothing(self):
    self.opt_in()
    self.assertFalse(
        bid2x_telemetry.send_solution_usage(
            DV360_LABEL,
            dv360_advertiser_ids=['Jane Doe'],
            dv360_partner_id='jane@example.com',
        )
    )
    self.assert_no_event_sent()

  def test_param_values_are_capped_at_id_boundaries(self):
    self.opt_in()
    advertiser_ids = [str(1000000 + index) for index in range(100)]
    bid2x_telemetry.send_solution_usage(
        DV360_LABEL, dv360_advertiser_ids=advertiser_ids
    )
    joined = self.tadau_instances[0].sent_events[0]['th_dv360_advertiser_id']
    # Tadau drops parameter values of 500 characters or more.
    self.assertLess(len(joined), 500)
    reported_ids = joined.split(',')
    self.assertEqual(reported_ids, advertiser_ids[: len(reported_ids)])
    self.assertLen(reported_ids, 62)

  def test_tadau_errors_are_fail_open(self):
    """A Tadau exception is logged as a warning and never raised."""
    self.opt_in()

    def fail():
      raise RuntimeError('Tadau failure')

    self.tadau_side_effect = fail
    with self.assertLogs('bid2x_telemetry', level='WARNING') as logs:
      self.assertFalse(
          bid2x_telemetry.send_solution_usage(
              GTM_LABEL, container_ids=['GTM-ABC1234']
          )
      )
    self.assertIn('non-fatal', logs.output[0])

  def test_slow_tadau_is_abandoned_after_the_timeout(self):
    """A Bid2X run never waits more than SEND_TIMEOUT_SECONDS for Tadau."""
    self.opt_in()
    release = threading.Event()
    self.tadau_side_effect = lambda: release.wait(10)
    self.addCleanup(_join_telemetry_threads)
    self.addCleanup(release.set)

    with mock.patch.object(bid2x_telemetry, 'SEND_TIMEOUT_SECONDS', 0.05):
      with self.assertLogs('bid2x_telemetry', level='WARNING') as logs:
        self.assertFalse(
            bid2x_telemetry.send_solution_usage(
                GTM_LABEL, container_ids=['GTM-ABC1234']
            )
        )
    self.assertIn('within 0.05 seconds', logs.output[0])

  def test_missing_tadau_is_fail_open(self):
    self.opt_in()
    with mock.patch.object(bid2x_telemetry, 'tadau', None):
      with self.assertLogs('bid2x_telemetry', level='WARNING'):
        self.assertFalse(
            bid2x_telemetry.send_solution_usage(
                GTM_LABEL, container_ids=['GTM-ABC1234']
            )
        )

  def test_unexpected_errors_are_fail_open(self):
    self.opt_in()
    with mock.patch.object(
        bid2x_telemetry,
        'build_product_account_params',
        autospec=True,
        side_effect=ValueError('bad'),
    ):
      with self.assertLogs('bid2x_telemetry', level='WARNING'):
        self.assertFalse(
            bid2x_telemetry.send_solution_usage(
                GTM_LABEL, container_ids=['GTM-ABC1234']
            )
        )


@absltest.skipIf(
    REAL_TADAU_MODULE is None, 'the tadau package is not installed'
)
class RealTadauTest(TelemetryTestCase):
  """Runs the real Tadau library with its HTTP call mocked."""

  def setUp(self):
    super().setUp()
    self.enter_context(
        mock.patch.object(bid2x_telemetry, 'tadau', REAL_TADAU_MODULE)
    )

    tadau_module = sys.modules[REAL_TADAU_MODULE.Tadau.__module__]
    self.http_errors = tadau_module.requests.exceptions
    self.mock_post = self.enter_context(
        mock.patch.object(tadau_module.requests, 'post', autospec=True)
    )
    self.mock_post.return_value.status_code = 204
    self.opt_in()

  def sent_payloads(self):
    """Returns the GA4 payloads posted by Tadau (and checks their URL)."""
    payloads = []
    for call in self.mock_post.call_args_list:
      self.assertEqual(call.kwargs['url'], TADAU_URL)
      payloads.append(json.loads(call.kwargs['data']))
    return payloads

  def test_payload_matches_the_telemetry_schema(self):
    """Tadau posts exactly the expected payload, booleans included."""
    self.assertTrue(
        bid2x_telemetry.send_solution_usage(
            GTM_LABEL, container_ids=['GTM-ABC1234']
        )
    )
    payloads = self.sent_payloads()
    self.assertLen(payloads, 1)
    payload = payloads[0]
    self.assertEqual(uuid.UUID(payload.pop('client_id')).version, 4)
    params = payload['events'][0]['params']
    self.assertEqual(uuid.UUID(params.pop('external_event_id')).version, 4)
    self.assertEqual(
        payload,
        {
            'non_personalized_ads': True,
            'events': [{
                'name': 'SOLUTION_USAGE',
                'params': {
                    'app': 'Bid2X',
                    'is_agent_event': False,
                    'non_personalized_ads': False,
                    'label': GTM_LABEL,
                    'th_container_id': 'GTM-ABC1234',
                },
            }],
        },
    )
    # Tadau would drop these if they were event parameters.
    self.assertIs(params['is_agent_event'], False)
    self.assertIs(params['non_personalized_ads'], False)

  def test_consecutive_events_do_not_share_parameters(self):
    """A new Tadau instance per event avoids Tadau's in-place mutation bug."""
    bid2x_telemetry.send_solution_usage(
        GTM_LABEL, container_ids=['GTM-ABC1234']
    )
    bid2x_telemetry.send_solution_usage(
        DV360_LABEL, dv360_advertiser_ids=['2222222'], dv360_partner_id=999999
    )
    payloads = self.sent_payloads()
    self.assertLen(payloads, 2)
    first = payloads[0]['events'][0]['params']
    second = payloads[1]['events'][0]['params']
    self.assertEqual(first['label'], GTM_LABEL)
    self.assertNotIn('th_dv360_advertiser_id', first)
    self.assertEqual(second['label'], DV360_LABEL)
    self.assertEqual(second['th_dv360_advertiser_id'], '2222222')
    self.assertNotIn('th_container_id', second)

  def test_no_request_when_opted_out(self):
    os.environ[bid2x_telemetry.OPT_IN_ENV_VAR] = 'false'
    bid2x_telemetry.send_solution_usage(
        GTM_LABEL, container_ids=['GTM-ABC1234']
    )
    self.mock_post.assert_not_called()

  def test_connection_error_is_reported_as_a_single_warning(self):
    self.mock_post.side_effect = self.http_errors.ConnectionError('unreachable')
    self.assert_failure_is_reported_as_a_single_warning()

  def test_http_error_status_is_reported_as_a_single_warning(self):
    self.mock_post.return_value.raise_for_status.side_effect = (
        self.http_errors.HTTPError('500 Server Error')
    )
    self.assert_failure_is_reported_as_a_single_warning()

  def assert_failure_is_reported_as_a_single_warning(self):
    """Asserts that Tadau's error logs become one non-fatal Bid2X warning.

    Tadau logs failures as errors with a traceback (through absl).  Bid2X
    must drop those records and log a single warning of its own instead.
    """
    with self.assertLogs(level='DEBUG') as logs:
      self.assertFalse(
          bid2x_telemetry.send_solution_usage(
              GTM_LABEL, container_ids=['GTM-ABC1234']
          )
      )
    warnings = [r for r in logs.records if r.levelno >= logging.WARNING]
    self.assertLen(warnings, 1)
    self.assertEqual(warnings[0].name, 'bid2x_telemetry')
    self.assertEqual(warnings[0].levelno, logging.WARNING)
    self.assertNotIn('absl', [record.name for record in logs.records])

  def test_logging_configuration_is_not_changed(self):
    """absl (used by Tadau) must not call logging.basicConfig()."""
    # absl configures the root logger when the root logger has no handlers.
    with mock.patch.object(logging.root, 'handlers', []):
      self.assertTrue(
          bid2x_telemetry.send_solution_usage(
              GTM_LABEL, container_ids=['GTM-ABC1234']
          )
      )
      self.assertEqual(logging.root.handlers, [])


# ---------------------------------------------------------------------------
# install.sh telemetry question.
# ---------------------------------------------------------------------------
@absltest.skipIf(shutil.which('bash') is None, 'bash is not available')
class InstallScriptTest(parameterized.TestCase):
  """Tests the telemetry question asked by install.sh."""

  def setUp(self):
    super().setUp()
    self.script = INSTALL_SH.read_text()

  def test_install_sh_is_valid_bash(self):
    """install.sh passes a bash syntax check."""
    result = subprocess.run(
        ['bash', '-n', str(INSTALL_SH)],
        capture_output=True,
        text=True,
        check=False,
    )
    self.assertEqual(result.returncode, 0, result.stderr)

  def test_telemetry_is_false_unless_the_question_is_answered(self):
    """Telemetry defaults to False and is asked about before installing."""
    default = re.search(r'^TELEMETRY_OPT_IN=False$', self.script, re.M)
    env_default = re.search(
        r'^TELEMETRY_ENV_VALUE="false"$', self.script, re.M
    )
    question = re.search(r'^  ask_telemetry_opt_in$', self.script, re.M)
    first_step = self.script.index('# Set up the environment.')
    self.assertIsNotNone(default)
    self.assertIsNotNone(env_default)
    self.assertIsNotNone(question)
    # The question is asked before anything is installed.
    self.assertLess(default.start(), question.start())
    self.assertLess(question.start(), first_step)

  def _answer(self, answer):
    """Runs install.sh's ask_telemetry_opt_in() with the given input.

    Args:
      answer: The text typed by the user (stdin of the question).

    Returns:
      'TELEMETRY_OPT_IN TELEMETRY_ENV_VALUE' as set by the question.
    """
    function = re.search(
        r'^ask_telemetry_opt_in\(\) \{$.*?^\}$', self.script, re.M | re.S
    ).group(0)
    result = subprocess.run(
        [
            'bash',
            '-c',
            f'{function}\n'
            'ask_telemetry_opt_in > /dev/null\n'
            'printf "%s %s" "$TELEMETRY_OPT_IN" "$TELEMETRY_ENV_VALUE"',
        ],
        input=answer,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return result.stdout

  @parameterized.named_parameters(
      ('no_input', ''),
      ('enter', '\n'),
      ('false', 'False\n'),
      ('no', 'no\n'),
      ('yes', 'yes\n'),
      ('y', 'y\n'),
      ('one', '1\n'),
      ('maybe', 'maybe\n'),
  )
  def test_any_other_answer_keeps_telemetry_false(self, answer):
    self.assertEqual(self._answer(answer), 'False false')

  @parameterized.named_parameters(
      ('capitalized', 'True\n'),
      ('lowercase', 'true\n'),
      ('uppercase_with_spaces', ' TRUE \n'),
  )
  def test_answering_true_enables_telemetry(self, answer):
    self.assertEqual(self._answer(answer), 'True true')

  def test_every_cloud_run_job_receives_the_answer(self):
    """Every Cloud Run Job deployment passes BID2X_TELEMETRY_OPT_IN."""
    deploy_commands = re.findall(
        r'gcloud run jobs deploy .*?"\$\{QUIET\}"', self.script, re.S
    )
    self.assertLen(deploy_commands, 3)
    env_flag = (
        f'--set-env-vars="{bid2x_telemetry.OPT_IN_ENV_VAR}='
        '${TELEMETRY_ENV_VALUE}"'
    )
    for command in deploy_commands:
      with self.subTest(command=command.splitlines()[0]):
        self.assertIn(env_flag, command)


# ---------------------------------------------------------------------------
# Google Privacy Policy links.
# ---------------------------------------------------------------------------
class PrivacyPolicyLinkTest(parameterized.TestCase):
  """Tests that the docs and the opt-in points link the Privacy Policy."""

  @parameterized.parameters(
      'README.md',
      'budget2x/README.md',
      'install.sh',
      'budget2x/budget2x.js',
  )
  def test_links_the_google_privacy_policy(self, relative_path):
    self.assertIn(
        PRIVACY_POLICY_URL,
        (REPO_ROOT / relative_path).read_text(encoding='utf-8'),
    )


# ---------------------------------------------------------------------------
# Application start-up output.
# ---------------------------------------------------------------------------
class ApplicationTest(TelemetryTestCase):
  """Tests the telemetry information in the application start-up output."""

  def _make_application(self):
    modules = _import_app_modules()
    with _patch_gspread_service_account():
      return modules.application.Bid2xApplication(
          bid2x_var.API_SCOPES,
          bid2x_var.API_NAME,
          bid2x_var.API_VERSION,
          bid2x_var.SPREADSHEET_KEY,
          'client-secret.json',
          'DV',
      )

  def test_startup_output_shows_the_telemetry_opt_in(self):
    app = self._make_application()
    self.assertIn('telemetry_opt_in: False\n', str(app))
    self.opt_in()
    self.assertIn('telemetry_opt_in: True\n', str(app))


# ---------------------------------------------------------------------------
# SA360 / GTM hook.
# ---------------------------------------------------------------------------
def _fake_gtm_service(public_id='GTM-ABC1234', publish_ok=True):
  """Returns a fake GTM API service for update_gtm_variable().

  googleapiclient builds its resources at runtime from the API discovery
  document, so they cannot be autospecced: a MagicMock chain is used instead.

  Args:
    public_id: The public container ID in the publish response (None to omit
      it).
    publish_ok: Whether the publish call returns a successful response.

  Returns:
    The fake GTM API service.
  """
  service = mock.MagicMock(name='tagmanager')
  containers = service.accounts.return_value.containers.return_value
  workspaces = containers.workspaces.return_value
  workspaces.create.return_value.execute.return_value = {
      'fingerprint': '1700000000000',
      'accountId': '4702585451',
      'containerId': '12659025',
      'workspaceId': '676',
  }
  variables = workspaces.variables.return_value
  variables.get.return_value.execute.return_value = {
      'parameter': [{'value': 'function() { return 0; }'}]
  }
  # The API echoes the updated variable back.
  variables.update.side_effect = lambda path, body: mock.MagicMock(
      execute=mock.MagicMock(return_value=body)
  )
  workspaces.create_version.return_value.execute.return_value = {
      'containerVersion': {'containerVersionId': '42'}
  }
  publish_response = {}
  if publish_ok:
    container = {'publicId': public_id} if public_id else {}
    publish_response = {
        'compilerError': False,
        'containerVersion': {
            'containerVersionId': '42',
            'container': container,
        },
    }
  publish = containers.versions.return_value.publish
  publish.return_value.execute.return_value = publish_response
  return service


class GtmPublishTelemetryTest(TelemetryTestCase):
  """Tests the SA360/GTM telemetry hook in bid2x_gtm.py and main.py."""

  def setUp(self):
    super().setUp()
    self.modules = _import_app_modules()

  def _make_zone(self, name='GTM_T1', container_id=12659025):
    return self.modules.gtm_model.Bid2xGTMModel(
        name, 4702585451, container_id, 675, 113, 3, 2, 3, 4
    )

  def _make_platform(self, action_update_scripts=True, action_test=False):
    """Returns a Bid2xGTM whose spreadsheet and script generation are faked.

    Args:
      action_update_scripts: Whether the update (publish) action is enabled.
      action_test: Whether the test action is enabled.

    Returns:
      The platform object.
    """
    platform = self.modules.gtm.Bid2xGTM(_fake_sheet(self.modules), False)
    self.enter_context(
        mock.patch.object(
            platform,
            'read_sheets_data',
            autospec=True,
            return_value=mock.sentinel.index_df,
        )
    )
    self.enter_context(
        mock.patch.object(
            platform,
            'write_javascript_function',
            autospec=True,
            return_value='function() { return 1.0; }',
        )
    )
    platform.action_update_scripts = action_update_scripts
    platform.action_test = action_test
    return platform

  def _make_app(self, platform, zones, service):
    return types.SimpleNamespace(
        platform_type='GTM',
        platform_object=platform,
        zone_array=zones,
        auth=_fake_auth(self.modules),
        sheet=_fake_sheet(self.modules),
        service=service,
        json_auth_file='gtm_auth_file.json',
        service_account_email='bid2x@example.iam.gserviceaccount.com',
        debug=False,
        trace=False,
    )

  def test_update_gtm_variable_records_public_container_id(self):
    platform = self._make_platform()
    with contextlib.redirect_stdout(io.StringIO()):
      published = platform.update_gtm_variable(
          _fake_gtm_service(), 'function() {}', self._make_zone()
      )
    self.assertTrue(published)
    self.assertEqual(platform.last_published_container_id, 'GTM-ABC1234')

  def test_update_gtm_variable_falls_back_to_numeric_container_id(self):
    platform = self._make_platform()
    with contextlib.redirect_stdout(io.StringIO()):
      published = platform.update_gtm_variable(
          _fake_gtm_service(public_id=None), 'function() {}', self._make_zone()
      )
    self.assertTrue(published)
    self.assertEqual(platform.last_published_container_id, '12659025')

  @parameterized.named_parameters(
      ('none', None),
      ('string', 'published'),
      ('list', []),
      ('no_container_version', {'containerVersion': None}),
  )
  def test_get_published_container_id_handles_unexpected_responses(
      self, response
  ):
    zone = self._make_zone()
    self.assertEqual(
        self.modules.gtm.get_published_container_id(response, zone), '12659025'
    )

  def test_process_script_collects_published_containers(self):
    platform = self._make_platform()
    zones = [self._make_zone('GTM_T1'), self._make_zone('GTM_T2')]
    with contextlib.redirect_stdout(io.StringIO()):
      platform.process_script(_fake_gtm_service(), zones, test_flag=False)
    self.assertEqual(platform.published_container_ids, ['GTM-ABC1234'])

  def test_process_script_test_flag_never_publishes_or_collects(self):
    platform = self._make_platform()
    service = _fake_gtm_service()
    with contextlib.redirect_stdout(io.StringIO()):
      platform.process_script(service, [self._make_zone()], test_flag=True)
    self.assertEmpty(platform.published_container_ids)
    service.accounts.assert_not_called()

  def test_process_script_publish_failure_collects_nothing(self):
    platform = self._make_platform()
    with contextlib.redirect_stdout(io.StringIO()):
      platform.process_script(
          _fake_gtm_service(publish_ok=False),
          [self._make_zone()],
          test_flag=False,
      )
    self.assertEmpty(platform.published_container_ids)

  def test_main_gtm_publish_sends_one_event_when_opted_in(self):
    self.opt_in()
    app = self._make_app(
        self._make_platform(), [self._make_zone()], _fake_gtm_service()
    )
    self.assertEqual(_run_main(app), 0)
    self.assert_single_event(GTM_LABEL, {'th_container_id': 'GTM-ABC1234'})

  def test_main_gtm_publish_reports_numeric_id_without_public_id(self):
    self.opt_in()
    app = self._make_app(
        self._make_platform(),
        [self._make_zone()],
        _fake_gtm_service(public_id=None),
    )
    self.assertEqual(_run_main(app), 0)
    self.assert_single_event(GTM_LABEL, {'th_container_id': '12659025'})

  def test_main_gtm_publish_default_opted_out_sends_nothing(self):
    platform = self._make_platform()
    app = self._make_app(platform, [self._make_zone()], _fake_gtm_service())
    self.assertEqual(_run_main(app), 0)
    self.assertEqual(platform.published_container_ids, ['GTM-ABC1234'])
    self.assert_no_event_sent()

  def test_main_gtm_action_test_never_sends_even_when_opted_in(self):
    self.opt_in()
    service = _fake_gtm_service()
    app = self._make_app(
        self._make_platform(action_update_scripts=False, action_test=True),
        [self._make_zone()],
        service,
    )
    self.assertEqual(_run_main(app), 0)
    service.accounts.assert_not_called()
    self.assert_no_event_sent()

  def test_main_gtm_publish_failure_sends_nothing_even_when_opted_in(self):
    self.opt_in()
    app = self._make_app(
        self._make_platform(),
        [self._make_zone()],
        _fake_gtm_service(publish_ok=False),
    )
    self.assertEqual(_run_main(app), 0)
    self.assert_no_event_sent()

  def test_main_gtm_telemetry_errors_never_fail_the_run(self):
    self.opt_in()

    def fail():
      raise OSError('network unreachable')

    self.tadau_side_effect = fail
    app = self._make_app(
        self._make_platform(), [self._make_zone()], _fake_gtm_service()
    )
    with self.assertLogs('bid2x_telemetry', level='WARNING'):
      self.assertEqual(_run_main(app), 0)


# ---------------------------------------------------------------------------
# DV360 hook.
# ---------------------------------------------------------------------------
class Dv360UpdateTelemetryTest(TelemetryTestCase):
  """Tests the DV360 telemetry hook in main.py."""

  def setUp(self):
    super().setUp()
    self.modules = _import_app_modules()

  def _make_zone(self, name, advertiser_id, update_ok=True):
    zone = mock.create_autospec(self.modules.model.Bid2xModel, instance=True)
    zone.name = name
    zone.advertiser_id = advertiser_id
    zone.algorithm_id = 5555555
    zone.update_custom_bidding_scripts.return_value = update_ok
    return zone

  def _make_app(
      self,
      zones,
      *,
      actions=('action_update_scripts',),
      current_script='return 0;',
  ):
    """Returns a fake DV360 application for main.main().

    Args:
      zones: The zones to process.
      actions: The DV360 actions that are enabled.
      current_script: The custom bidding script currently in DV360.

    Returns:
      The fake application object.
    """
    platform = mock.create_autospec(self.modules.dv.Bid2xDV, instance=True)
    for action in DV_ACTIONS:
      setattr(platform, action, action in actions)
    platform.partner_id = 999999
    platform.advertiser_id = 8888888
    platform.cb_algo_id = 777777
    platform.new_algo_name = 'bid2x'
    platform.new_algo_display_name = 'bid2x'
    platform.cb_tmp_file_prefix = 'cb_script_test'
    platform.line_item_name_pattern = 'bid2x'
    platform.defer_pattern = False
    platform.generate_cb_script_max_of_conversion_counts.return_value = (
        'return max_aggregate([...]);'
    )
    platform.read_cb_algorithm_by_id.return_value = current_script
    return types.SimpleNamespace(
        platform_type='DV',
        platform_object=platform,
        zone_array=zones,
        auth=_fake_auth(self.modules),
        sheet=_fake_sheet(self.modules),
        # Only passed through to the (autospecced) platform methods.
        service=mock.sentinel.displayvideo_service,
        json_auth_file='client-secret.json',
        service_account_email='bid2x@example.iam.gserviceaccount.com',
        debug=False,
        trace=False,
    )

  def _default_zones(self):
    return [
        self._make_zone('C1', 2222222),
        self._make_zone('C2', 2222222),
        self._make_zone('C3', 3333333),
    ]

  def test_main_dv360_update_sends_one_event_when_opted_in(self):
    self.opt_in()
    app = self._make_app(self._default_zones())
    self.assertEqual(_run_main(app), 0)
    self.assert_single_event(
        DV360_LABEL,
        {
            'th_dv360_advertiser_id': '2222222,3333333',
            'th_dv360_partner_id': '999999',
        },
    )

  def test_main_dv360_update_default_opted_out_sends_nothing(self):
    zones = self._default_zones()
    app = self._make_app(zones)
    self.assertEqual(_run_main(app), 0)
    zones[0].update_custom_bidding_scripts.assert_called_once()
    self.assert_no_event_sent()

  def test_main_dv360_unchanged_scripts_send_nothing(self):
    self.opt_in()
    zones = self._default_zones()
    app = self._make_app(zones, current_script='return max_aggregate([...]);')
    self.assertEqual(_run_main(app), 0)
    for zone in zones:
      zone.update_custom_bidding_scripts.assert_not_called()
    self.assert_no_event_sent()

  def test_main_dv360_failed_updates_send_nothing(self):
    self.opt_in()
    zones = [
        self._make_zone('C1', 2222222, update_ok=False),
        self._make_zone('C2', 3333333, update_ok=False),
    ]
    self.assertEqual(_run_main(self._make_app(zones)), 0)
    self.assert_no_event_sent()

  def test_main_dv360_reports_only_updated_advertisers(self):
    self.opt_in()
    zones = [
        self._make_zone('C1', 2222222, update_ok=False),
        self._make_zone('C2', 3333333, update_ok=True),
    ]
    self.assertEqual(_run_main(self._make_app(zones)), 0)
    self.assert_single_event(
        DV360_LABEL,
        {
            'th_dv360_advertiser_id': '3333333',
            'th_dv360_partner_id': '999999',
        },
    )

  @parameterized.parameters(
      'action_list_algos',
      'action_list_scripts',
      'action_create_algorithm',
      'action_update_spreadsheet',
      'action_remove_algorithm',
      'action_test',
  )
  def test_main_dv360_other_actions_never_send_even_when_opted_in(self, action):
    """No action other than action_update_scripts uploads or reports usage."""
    self.opt_in()
    zones = self._default_zones()
    app = self._make_app(zones, actions=(action,))
    self.assertEqual(_run_main(app), 0)
    for zone in zones:
      zone.update_custom_bidding_scripts.assert_not_called()
    self.assert_no_event_sent()

  def test_main_dv360_explicit_opt_out_sends_nothing(self):
    os.environ[bid2x_telemetry.OPT_IN_ENV_VAR] = 'false'
    self.assertEqual(_run_main(self._make_app(self._default_zones())), 0)
    self.assert_no_event_sent()

  def test_main_dv360_telemetry_errors_never_fail_the_run(self):
    self.opt_in()

    def fail():
      raise TimeoutError('timed out')

    self.tadau_side_effect = fail
    app = self._make_app(self._default_zones())
    with self.assertLogs('bid2x_telemetry', level='WARNING'):
      self.assertEqual(_run_main(app), 0)
    app.sheet.update_cb_scripts_tab.assert_called()


if __name__ == '__main__':
  absltest.main()
