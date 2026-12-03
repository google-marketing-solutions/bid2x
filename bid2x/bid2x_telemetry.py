"""BidToX - bid2x_telemetry module.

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

  Anonymous, opt-in usage telemetry for Bid2X.

  When, and only when, the user opted in, a single anonymous 'SOLUTION_USAGE'
  event is sent to Google with the open-source Tadau library
  (https://github.com/google-marketing-solutions/tadau).

  Privacy and reliability guarantees:
    * Telemetry is DISABLED (opted out) by default.  install.sh asks the user
      during the installation and the answer is False unless the user
      explicitly answers True.  Only then are the Cloud Run Jobs deployed with
      the BID2X_TELEMETRY_OPT_IN=true environment variable.  Without it Tadau
      is never called and no network request is made.
    * Only anonymous data is sent: random UUIDs, the solution name, a static
      label and the IDs of the GTM containers / DV360 advertisers that were
      updated (plus the DV360 partner ID).  No PII, credentials, spreadsheet
      data, campaign names or generated scripts are ever sent.
    * Fail-open: a Bid2X run waits at most SEND_TIMEOUT_SECONDS for Tadau and
      every error is only logged as a warning, so telemetry can never fail,
      delay or alter a Bid2X run.

  Tadau 1.0.8 integration notes:
    * Tadau sends requests without a timeout, so send_events() runs in a
      daemon thread that is waited for at most SEND_TIMEOUT_SECONDS.
    * Tadau drops falsy event parameters, so the static parameters (including
      is_agent_event=False and non_personalized_ads=False) are passed as
      fixed_dimensions, which Tadau sends unchanged.
    * Tadau merges the event parameters into its fixed_dimensions dict in
      place, so a new Tadau instance (with a new dict) is used for every event.
    * Tadau logs failures as errors with a traceback (through absl, which also
      configures the root logger on first use).  Bid2X reports them as one
      concise warning instead and leaves the logging configuration unchanged.

  This module intentionally does not depend on any other Bid2X module so it
  can be imported and unit tested without side effects.
"""

from collections.abc import Iterable, Iterator, Mapping, Sequence
import contextlib
import dataclasses
import logging
import os
import re
import threading
import uuid

try:
  import tadau  # pylint: disable=g-import-not-at-top
except Exception:  # pylint: disable=broad-exception-caught
  # tadau is a pinned dependency.  If it cannot be imported, telemetry is
  # simply not sent: it must never stop Bid2X from running.
  tadau = None

# Where usage events are sent.  These values are the same for every
# installation (budget2x.js uses the same ones), so they are constants
# rather than configuration: the user's opt-in (OPT_IN_ENV_VAR) is the
# only per-installation setting.  The API secret can only be used to send
# events; it cannot read any data.
_MEASUREMENT_ID = 'G-Z2TKLQZ79K'
_API_SECRET = 'S7toNnNZQPWzViq44q_8gg'

# The usage event and the solution name reported with it.
_EVENT_NAME = 'SOLUTION_USAGE'
_APP_NAME = 'Bid2X'

# Maximum time a Bid2X run waits for Tadau to send an event.
SEND_TIMEOUT_SECONDS = 5

# Environment variable set on the Cloud Run Jobs by install.sh ('true' only
# when the user answered True to the installer's telemetry question).
OPT_IN_ENV_VAR = 'BID2X_TELEMETRY_OPT_IN'

# Static, non-PII labels describing the action that was performed.
LABEL_GTM_PUBLISH = 'bid2x_gtm_publish'
LABEL_DV360_CB_UPDATE = 'bid2x_dv360_cb_update'

# Tadau drops parameter values of 500 characters or more.
MAX_PARAM_VALUE_LENGTH = 499

_TRUE_VALUES = frozenset({'true', '1', 'yes'})

# Product account IDs are short alphanumeric tokens such as '2222222' or
# 'GTM-ABC1234'.  Anything else (for example an e-mail address, a URL or a
# name entered by mistake) is dropped so that it can never be transmitted.
_SAFE_ID_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')

_LOGGER = logging.getLogger(__name__)


def is_telemetry_enabled() -> bool:
  """Returns whether the user opted in to anonymous usage telemetry.

  install.sh sets the BID2X_TELEMETRY_OPT_IN environment variable of the
  deployed Cloud Run Jobs to 'true' only when the user answered True to the
  installer's telemetry question, and to 'false' otherwise.  Only 'true', '1'
  or 'yes' (case-insensitive) enable telemetry: a missing variable or any
  other value keeps it disabled.

  Returns:
    True if telemetry is enabled, False otherwise.
  """
  value = os.environ.get(OPT_IN_ENV_VAR, '')
  return value.strip().lower() in _TRUE_VALUES


def _split_ids(values: str | int | Iterable[str | int] | None) -> list[str]:
  """Flattens a single ID, a comma-separated string or a sequence of IDs."""
  if values is None or isinstance(values, bool):
    return []
  if isinstance(values, str) or not isinstance(values, Iterable):
    values = [values]
  split_values = []
  for value in values:
    if value is None or isinstance(value, bool):
      continue
    split_values.extend(str(value).split(','))
  return split_values


def _sanitize_id(value: str) -> str:
  """Returns a safe product account ID or '' if empty, unset or unsafe."""
  value = value.strip()
  # Bid2X uses 0 as the 'uninitialized' value for numeric IDs.
  if value == '0' or not _SAFE_ID_PATTERN.match(value):
    return ''
  return value


def _join_ids(ids: Iterable[str]) -> str:
  """Deduplicates (keeping order) and comma-joins IDs.

  The joined value is kept within MAX_PARAM_VALUE_LENGTH without ever
  truncating an individual ID.

  Args:
    ids: The IDs to join.  Empty IDs are ignored.

  Returns:
    The comma-separated, deduplicated IDs.
  """
  unique_ids = []
  for an_id in ids:
    if an_id and an_id not in unique_ids:
      unique_ids.append(an_id)

  joined = ''
  for an_id in unique_ids:
    candidate = f'{joined},{an_id}' if joined else an_id
    if len(candidate) > MAX_PARAM_VALUE_LENGTH:
      _LOGGER.debug('Bid2X telemetry: too many IDs, only part are reported.')
      break
    joined = candidate
  return joined


def build_product_account_params(
    *,
    container_ids: Sequence[str] = (),
    dv360_advertiser_ids: Sequence[str] = (),
    dv360_partner_id: str | int | None = None,
) -> Mapping[str, str]:
  """Builds the event parameters with the updated product account IDs.

  Args:
    container_ids: GTM container IDs (public 'GTM-XXXXXXX' or numeric IDs).
    dv360_advertiser_ids: DV360 advertiser IDs.
    dv360_partner_id: DV360 partner ID.

  Returns:
    The parameters that have at least one valid ID.
  """
  candidate_ids = {
      'th_container_id': [
          _sanitize_id(value) for value in _split_ids(container_ids)
      ],
      'th_dv360_advertiser_id': [
          _sanitize_id(value) for value in _split_ids(dv360_advertiser_ids)
      ],
      'th_dv360_partner_id': [
          _sanitize_id(value) for value in _split_ids(dv360_partner_id)
      ],
  }

  params = {}
  for param_name, ids in candidate_ids.items():
    joined_ids = _join_ids(ids)
    if joined_ids:
      params[param_name] = joined_ids
  return params


def _fixed_dimensions() -> dict[str, str | bool]:
  """Returns a new dict with the static parameters sent with every event.

  They are passed to Tadau as fixed_dimensions because Tadau sends those
  unchanged, while it drops falsy event parameters such as False.

  Returns:
    The static event parameters.
  """
  return {
      'app': _APP_NAME,
      'is_agent_event': False,
      'non_personalized_ads': False,
  }


def build_tadau_event(
    label: str, product_account_params: Mapping[str, str]
) -> dict[str, str]:
  """Builds the SOLUTION_USAGE event passed to Tadau.send_events().

  Args:
    label: Static, non-PII label describing the action that was performed.
    product_account_params: The product account ID parameters.

  Returns:
    The Tadau event.  Tadau uses 'name' and 'client_id' for the request and
    sends the other keys as event parameters.
  """
  event = {
      'name': _EVENT_NAME,
      # Anonymous random IDs, generated for every event and never stored.
      'client_id': str(uuid.uuid4()),
      'external_event_id': str(uuid.uuid4()),
      'label': str(label),
  }
  event.update(product_account_params)
  return event


def _is_tadau_record(record: logging.LogRecord) -> bool:
  """Returns whether a log record was emitted by the Tadau library."""
  path = os.path.normpath(record.pathname or '')
  return (
      os.path.basename(path) == 'measurement_protocol.py'
      and os.path.basename(os.path.dirname(path)) == 'tadau'
  )


@dataclasses.dataclass
class _SendOutcome:
  """The outcome of one Tadau send, updated by its worker thread.

  Attributes:
    done: Whether the worker thread has finished.
    failed: Whether Tadau raised an exception or logged an error.
  """

  done: bool = False
  failed: bool = False


# The outcome of the Tadau send running in each worker thread, by thread id.
_tadau_outcomes: dict[int, _SendOutcome] = {}


class _TadauLogFilter(logging.Filter):
  """Replaces Tadau's log records with a concise, non-fatal Bid2X warning.

  Tadau logs failures as errors with a full traceback and successful sends
  with the full payload.  Telemetry problems are non-fatal for Bid2X, so
  Tadau's records are dropped and failures are remembered for the sending
  thread; send_solution_usage() then logs a single warning.
  """

  def filter(self, record: logging.LogRecord) -> bool:
    if not _is_tadau_record(record):
      return True
    outcome = _tadau_outcomes.get(record.thread)
    if outcome is not None and record.levelno >= logging.WARNING:
      outcome.failed = True
    return False


_TADAU_LOG_FILTER = _TadauLogFilter()


def _install_tadau_log_filter() -> None:
  """Attaches the Tadau log filter to the absl logger used by Tadau."""
  absl_logger = logging.getLogger('absl')
  if _TADAU_LOG_FILTER not in absl_logger.filters:
    absl_logger.addFilter(_TADAU_LOG_FILTER)


@contextlib.contextmanager
def _preserve_root_logging() -> Iterator[None]:
  """Stops absl (used by Tadau) from calling logging.basicConfig().

  absl configures the root logger on its first log call when the root logger
  has no handlers.  Telemetry must not change how Bid2X logs, so a
  NullHandler is attached to the root logger while Tadau runs.

  Yields:
    None.
  """
  if logging.root.handlers:
    yield
    return
  null_handler = logging.NullHandler()
  logging.root.addHandler(null_handler)
  try:
    yield
  finally:
    logging.root.removeHandler(null_handler)


def _send_with_tadau(event: dict[str, str], outcome: _SendOutcome) -> None:
  """Sends one event with a new Tadau instance (runs in a worker thread).

  Args:
    event: The Tadau event to send.
    outcome: Updated when the send fails and when it is done.
  """
  thread_id = threading.get_ident()
  _tadau_outcomes[thread_id] = outcome
  try:
    # A new instance (and fixed_dimensions dict) per event: Tadau merges the
    # event parameters into fixed_dimensions in place.  opt_in=True is safe
    # here because send_solution_usage() already checked the user's opt-in.
    tadau_client = tadau.Tadau(
        api_secret=_API_SECRET,
        measurement_id=_MEASUREMENT_ID,
        opt_in=True,
        fixed_dimensions=_fixed_dimensions(),
    )
    tadau_client.send_events([event])
  except Exception:  # pylint: disable=broad-exception-caught
    # Fail-open: send_solution_usage() reports the failure as a warning.
    outcome.failed = True
  finally:
    _tadau_outcomes.pop(thread_id, None)
    outcome.done = True


def send_solution_usage(
    label: str,
    *,
    container_ids: Sequence[str] = (),
    dv360_advertiser_ids: Sequence[str] = (),
    dv360_partner_id: str | int | None = None,
) -> bool:
  """Sends one anonymous SOLUTION_USAGE event, only if the user opted in.

  Tadau is not called (and no network request is made) when telemetry is
  disabled, which is the default, or when there is no product account ID to
  report.  This function never raises.

  Args:
    label: Static, non-PII label describing the action that was performed.
    container_ids: GTM container IDs that were published.
    dv360_advertiser_ids: DV360 advertiser IDs whose scripts were updated.
    dv360_partner_id: DV360 partner ID.

  Returns:
    True if Tadau sent the event within SEND_TIMEOUT_SECONDS without
    reporting an error, False otherwise (disabled, nothing to report, timeout
    or any error).
  """
  try:
    if not is_telemetry_enabled():
      return False

    product_account_params = build_product_account_params(
        container_ids=container_ids,
        dv360_advertiser_ids=dv360_advertiser_ids,
        dv360_partner_id=dv360_partner_id,
    )
    if not product_account_params:
      _LOGGER.debug('Bid2X telemetry: no product account IDs, nothing sent.')
      return False

    if tadau is None:
      _LOGGER.warning(
          'Bid2X telemetry: event not sent (non-fatal): tadau is missing.'
      )
      return False

    _install_tadau_log_filter()
    outcome = _SendOutcome()
    worker = threading.Thread(
        target=_send_with_tadau,
        args=(build_tadau_event(label, product_account_params), outcome),
        name='bid2x-telemetry',
        daemon=True,
    )
    with _preserve_root_logging():
      worker.start()
      worker.join(SEND_TIMEOUT_SECONDS)

    if not outcome.done:
      _LOGGER.warning(
          'Bid2X telemetry: event not sent within %s seconds (non-fatal).',
          SEND_TIMEOUT_SECONDS,
      )
      return False
    if outcome.failed:
      _LOGGER.warning('Bid2X telemetry: event not sent (non-fatal).')
      return False

    _LOGGER.info('Bid2X telemetry: anonymous %s event sent.', _EVENT_NAME)
    return True

  except Exception as err:  # pylint: disable=broad-exception-caught
    # Fail-open: telemetry must never fail, delay or alter a Bid2X run.
    _LOGGER.warning(
        'Bid2X telemetry: event not sent (non-fatal): %s.', type(err).__name__
    )
    return False
