/**
 * =============================================================================
 * Unit tests for the opt-in usage telemetry in budget2x.js
 * =============================================================================
 *
 *  Copyright 2025 Google LLC
 *
 *  Licensed under the Apache License, Version 2.0 (the "License");
 *  you may not use this file except in compliance with the License.
 *  You may obtain a copy of the License at
 *
 *   https://www.apache.org/licenses/LICENSE-2.0
 *
 *  Unless required by applicable law or agreed to in writing, software
 *  distributed under the License is distributed on an "AS IS" BASIS,
 *  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 *  See the License for the specific language governing permissions and
 *  limitations under the License.
 *
 *  Description:
 *  Runs with plain Node.js (v18 or newer) and has no dependencies:
 *
 *      node --test budget2x/budget2x_test.js
 *
 *  budget2x.js is a Google Ads Script (no modules), so it is evaluated in an
 *  isolated vm context in which the Google Ads Scripts globals (AdsApp,
 *  AdsManagerApp, SpreadsheetApp, UrlFetchApp, Utilities and Logger) are
 *  in-memory fakes. No test makes a network call.
 */
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const SCRIPT_SOURCE =
    fs.readFileSync(path.join(__dirname, 'budget2x.js'), 'utf8');
const TELEMETRY_DISABLED_LINE = 'const ENABLE_TELEMETRY = false;';
const TELEMETRY_ENABLED_LINE = 'const ENABLE_TELEMETRY = true;';
const TELEMETRY_URL = 'https://www.google-analytics.com/mp/collect' +
    '?measurement_id=G-Z2TKLQZ79K&api_secret=S7toNnNZQPWzViq44q_8gg';
const PARENT_CUSTOMER_ID = '999-888-7777';

/**
 * Converts values created inside the vm context into plain test values.
 * @param {*} value A JSON-serializable value.
 * @return {*} A deep copy that belongs to the test realm.
 */
function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

/**
 * Builds a fake Google Ads Scripts iterator.
 * @param {!Array<*>} items The items to iterate over.
 * @return {!Object} The iterator.
 */
function makeIterator(items) {
  let index = 0;
  return {
    hasNext: () => index < items.length,
    next: () => items[index++],
    totalNumEntities: () => items.length,
  };
}

/**
 * Builds in-memory fakes for the Google Ads Scripts globals.
 * @param {!Object=} options Fake environment options.
 * @return {!Object} The globals plus recorders used by the assertions.
 */
function createFakeEnvironment({
  isPreview = false,
  keySheetRows = [['Zone A', '123-456-7890', 'TabA', 'On', 'B5']],
  tabs = {TabA: {startRow: 5, startCol: 2, rows: [['111', 50, 'On']]}},
  accounts = {
    '1234567890': {
      customerId: '1234567890',
      name: 'Child A',
      campaigns: {'111': {name: 'PMax A', budget: 10}},
    },
  },
  setAmountError = null,
  campaignLookupError = null,
  fetchImpl = null,
} = {}) {
  const logs = [];
  const fetchCalls = [];
  const selectCalls = [];
  const setAmountCalls = [];
  let uuidCounter = 0;

  const parentAccount = {
    getCustomerId: () => PARENT_CUSTOMER_ID,
    getName: () => 'Parent MCC',
    campaigns: {},
  };
  const accountFakes = {};
  for (const [accountId, account] of Object.entries(accounts)) {
    accountFakes[accountId] = {
      getCustomerId: () => account.customerId,
      getName: () => account.name,
      campaigns: account.campaigns,
    };
  }
  let currentAccount = parentAccount;

  const sheets = {
    KeySheet: {
      getDataRange: () => ({
        getValues: () => [
          ['Zone Name', 'MCC', 'Tab Name', 'Status', 'Reference'],
          ...keySheetRows,
        ],
      }),
    },
  };
  for (const [tabName, tab] of Object.entries(tabs)) {
    sheets[tabName] = {
      getRange: (rowOrReference) => {
        if (typeof rowOrReference === 'string') {
          return {getRow: () => tab.startRow, getColumn: () => tab.startCol};
        }
        return {getValues: () => tab.rows.map((row) => row.slice())};
      },
      getLastRow: () => tab.startRow + tab.rows.length - 1,
    };
  }
  const spreadsheet = {getSheetByName: (name) => sheets[name] || null};

  const campaignsInCurrentAccount = (ids) => ids
      .filter((id) => currentAccount.campaigns[id])
      .map((id) => {
        const campaign = currentAccount.campaigns[id];
        return {
          getName: () => campaign.name,
          getBudget: () => ({
            getAmount: () => campaign.budget,
            setAmount: (amount) => {
              setAmountCalls.push({campaignId: id, amount});
              if (setAmountError) {
                throw setAmountError;
              }
              if (!isPreview) {
                campaign.budget = amount;
              }
            },
          }),
        };
      });

  const globals = {
    Logger: {log: (message) => logs.push(String(message))},
    Utilities: {getUuid: () => `uuid-${++uuidCounter}`},
    UrlFetchApp: {
      fetch: (url, options) => {
        fetchCalls.push({url, options: plain(options)});
        if (fetchImpl) {
          return fetchImpl(url, options);
        }
        return {getResponseCode: () => 204, getContentText: () => ''};
      },
    },
    SpreadsheetApp: {openByUrl: () => spreadsheet},
    AdsApp: {
      currentAccount: () => currentAccount,
      getExecutionInfo: () => ({isPreview: () => isPreview}),
      performanceMaxCampaigns: () => {
        if (campaignLookupError) {
          throw campaignLookupError;
        }
        return {
          withIds: (ids) => ({
            get: () => makeIterator(campaignsInCurrentAccount(ids)),
          }),
        };
      },
    },
    AdsManagerApp: {
      accounts: () => ({
        withIds: (ids) => ({
          get: () => makeIterator(
              ids.map((id) => accountFakes[id]).filter(Boolean)),
        }),
      }),
      select: (account) => {
        selectCalls.push(account);
        currentAccount = account;
      },
    },
  };

  return {
    globals,
    logs,
    fetchCalls,
    selectCalls,
    setAmountCalls,
    parentAccount,
    accountFakes,
    accounts,
    spreadsheet,
  };
}

/**
 * Evaluates budget2x.js in a fresh vm context with fake globals.
 * @param {!Object=} options Use enableTelemetry: true to simulate a user that
 *     opted in; all other options configure the fake environment.
 * @return {!Object} The vm context, the fakes and an evaluate() helper.
 */
function loadBudget2x({enableTelemetry = false, ...environmentOptions} = {}) {
  let source = SCRIPT_SOURCE;
  if (enableTelemetry) {
    assert.ok(source.includes(TELEMETRY_DISABLED_LINE));
    source = source.replace(TELEMETRY_DISABLED_LINE, TELEMETRY_ENABLED_LINE);
  }
  const environment = createFakeEnvironment(environmentOptions);
  const context = vm.createContext(environment.globals);
  vm.runInContext(source, context, {filename: 'budget2x.js'});
  return {
    context,
    evaluate: (expression) => vm.runInContext(expression, context),
    ...environment,
  };
}

/**
 * Options for a run that updates budgets in two different accounts.
 * @return {!Object} Options for loadBudget2x().
 */
function twoAccountOptions() {
  return {
    keySheetRows: [
      ['Zone A', '123-456-7890', 'TabA', 'On', 'B5'],
      ['Zone B', '234-567-8901', 'TabB', 'On', 'C3'],
    ],
    tabs: {
      TabA: {startRow: 5, startCol: 2, rows: [['111', 50, 'On']]},
      TabB: {startRow: 3, startCol: 3, rows: [['222', 75, 'On']]},
    },
    accounts: {
      '1234567890': {
        customerId: '1234567890',
        name: 'Child A',
        campaigns: {'111': {name: 'PMax A', budget: 10}},
      },
      '2345678901': {
        customerId: '234-567-8901',
        name: 'Child B',
        campaigns: {'222': {name: 'PMax B', budget: 20}},
      },
    },
  };
}

test('telemetry is disabled (opted out) by default', () => {
  assert.equal(SCRIPT_SOURCE.split('const ENABLE_TELEMETRY =').length, 2);
  assert.ok(SCRIPT_SOURCE.includes(TELEMETRY_DISABLED_LINE));
  const {evaluate} = loadBudget2x();
  assert.equal(evaluate('ENABLE_TELEMETRY'), false);
  assert.equal(evaluate('TELEMETRY_MEASUREMENT_ID'), 'G-Z2TKLQZ79K');
  assert.equal(evaluate('TELEMETRY_API_SECRET'), 'S7toNnNZQPWzViq44q_8gg');
  assert.equal(evaluate('TELEMETRY_APP_NAME'), 'Budget2X');
});

test('script does not use PropertiesService or ES modules', () => {
  assert.ok(!SCRIPT_SOURCE.includes('PropertiesService'));
  assert.ok(!/^\s*(import|export)\s/m.test(SCRIPT_SOURCE));
});

test('default live run updates budgets with zero fetch calls', () => {
  const run = loadBudget2x(twoAccountOptions());
  run.context.main();
  assert.equal(run.setAmountCalls.length, 2);
  assert.equal(run.accounts['1234567890'].campaigns['111'].budget, 50);
  assert.equal(run.accounts['2345678901'].campaigns['222'].budget, 75);
  assert.equal(run.fetchCalls.length, 0);
});

test('opted-in live run sends exactly one SOLUTION_USAGE event', () => {
  const run = loadBudget2x({enableTelemetry: true, ...twoAccountOptions()});
  run.context.main();

  assert.equal(run.fetchCalls.length, 1);
  const [{url, options}] = run.fetchCalls;
  assert.equal(url, TELEMETRY_URL);
  assert.equal(options.method, 'post');
  assert.equal(options.contentType, 'application/json');
  assert.equal(options.muteHttpExceptions, true);
  assert.deepEqual(JSON.parse(options.payload), {
    client_id: 'uuid-1',
    non_personalized_ads: true,
    events: [{
      name: 'SOLUTION_USAGE',
      params: {
        app: 'Budget2X',
        is_agent_event: false,
        non_personalized_ads: false,
        external_event_id: 'uuid-2',
        label: 'budget2x_ads_script',
        th_google_ads_customer_id: '123-456-7890,234-567-8901',
      },
    }],
  });
  // Never sends an external MCC ID, campaign data or spreadsheet data.
  assert.ok(!options.payload.includes('th_google_ads_mcc_id'));
  assert.ok(!options.payload.includes(PARENT_CUSTOMER_ID));
  assert.ok(!options.payload.includes('PMax'));
  assert.ok(!options.payload.includes('docs.google.com'));
  assert.ok(run.logs.includes('Telemetry: anonymous usage event sent.'));
});

test('customer IDs are hyphenated and deduplicated across zones', () => {
  const options = twoAccountOptions();
  // A second zone for the first account must not duplicate its customer ID.
  options.keySheetRows.push(['Zone C', '1234567890', 'TabC', 'On', 'D2']);
  options.tabs.TabC = {startRow: 2, startCol: 4, rows: [['333', 30, 'On']]};
  options.accounts['1234567890'].campaigns['333'] =
      {name: 'PMax C', budget: 5};

  const run = loadBudget2x({enableTelemetry: true, ...options});
  run.context.main();

  assert.equal(run.setAmountCalls.length, 3);
  assert.equal(run.fetchCalls.length, 1);
  const params = JSON.parse(run.fetchCalls[0].options.payload).events[0].params;
  assert.equal(params.th_google_ads_customer_id, '123-456-7890,234-567-8901');
});

test('formatExternalCustomerId_ keeps or adds hyphens', () => {
  const {context} = loadBudget2x();
  assert.equal(context.formatExternalCustomerId_('1234567890'), '123-456-7890');
  assert.equal(context.formatExternalCustomerId_(1234567890), '123-456-7890');
  assert.equal(
      context.formatExternalCustomerId_('123-456-7890'), '123-456-7890');
  assert.equal(
      context.formatExternalCustomerId_(' 123-456-7890 '), '123-456-7890');
  assert.equal(context.formatExternalCustomerId_('12345'), '');
  assert.equal(context.formatExternalCustomerId_('user@example.com'), '');
  assert.equal(context.formatExternalCustomerId_(null), '');
  assert.equal(context.formatExternalCustomerId_(undefined), '');
});

test('applyBudgetsFromTab returns updated IDs and restores account', () => {
  const run = loadBudget2x();
  const updatedIds = run.context.applyBudgetsFromTab(
      run.spreadsheet, 'TabA', 'B5', '123-456-7890');
  assert.deepEqual(plain(updatedIds), ['123-456-7890']);
  assert.equal(run.selectCalls.length, 2);
  assert.equal(run.selectCalls[0], run.accountFakes['1234567890']);
  assert.equal(run.selectCalls.at(-1), run.parentAccount);
});

test('applyBudgetsFromTab restores the account even on errors', () => {
  const run = loadBudget2x({campaignLookupError: new Error('API down')});
  assert.throws(
      () => run.context.applyBudgetsFromTab(
          run.spreadsheet, 'TabA', 'B5', '123-456-7890'),
      /API down/);
  assert.equal(run.selectCalls.at(-1), run.parentAccount);
});

test('applyBudgetsFromTab returns no IDs for a missing tab', () => {
  const run = loadBudget2x();
  const updatedIds = run.context.applyBudgetsFromTab(
      run.spreadsheet, 'MissingTab', 'B5', '123-456-7890');
  assert.deepEqual(plain(updatedIds), []);
});

test('setCampaignBudget reports whether a budget changed', () => {
  const run = loadBudget2x();
  run.context.AdsManagerApp.select(run.accountFakes['1234567890']);
  assert.equal(run.context.setCampaignBudget('111', 60), true);
  assert.equal(run.context.setCampaignBudget('111', 60), false);
  assert.equal(run.context.setCampaignBudget('999', 60), false);

  const failing = loadBudget2x({setAmountError: new Error('quota')});
  failing.context.AdsManagerApp.select(failing.accountFakes['1234567890']);
  assert.equal(failing.context.setCampaignBudget('111', 60), false);
});

test('no telemetry in preview mode even when opted in', () => {
  const run = loadBudget2x({enableTelemetry: true, isPreview: true});
  run.context.main();
  assert.equal(run.setAmountCalls.length, 1);
  assert.equal(run.fetchCalls.length, 0);
  assert.ok(run.logs.includes('Telemetry: skipped (preview mode).'));
});

test('no telemetry when budgets are unchanged even when opted in', () => {
  const run = loadBudget2x({
    enableTelemetry: true,
    accounts: {
      '1234567890': {
        customerId: '123-456-7890',
        name: 'Child A',
        campaigns: {'111': {name: 'PMax A', budget: 50}},
      },
    },
  });
  run.context.main();
  assert.equal(run.setAmountCalls.length, 0);
  assert.equal(run.fetchCalls.length, 0);
});

test('no telemetry when budget.setAmount throws even when opted in', () => {
  const run = loadBudget2x({
    enableTelemetry: true,
    setAmountError: new Error('quota exceeded'),
  });
  run.context.main();
  assert.equal(run.setAmountCalls.length, 1);
  assert.equal(run.fetchCalls.length, 0);
  assert.ok(run.logs.some((line) => line.includes('FAILED')));
  assert.ok(run.logs.includes('Script finished.'));
});

test('no telemetry when the campaign is not found even when opted in', () => {
  const run = loadBudget2x({
    enableTelemetry: true,
    tabs: {TabA: {startRow: 5, startCol: 2, rows: [['404', 50, 'On']]}},
  });
  run.context.main();
  assert.equal(run.fetchCalls.length, 0);
});

test('fetch exceptions are caught and main() still completes', () => {
  const run = loadBudget2x({
    enableTelemetry: true,
    fetchImpl: () => {
      throw new Error('DNS error');
    },
  });
  assert.doesNotThrow(() => run.context.main());
  assert.equal(run.fetchCalls.length, 1);
  assert.equal(run.accounts['1234567890'].campaigns['111'].budget, 50);
  assert.ok(run.logs.some((line) => line.startsWith(
      'WARNING (non-fatal): Telemetry could not be sent: Error: DNS error')));
  assert.ok(run.logs.includes('Script finished.'));
});

test('non-2xx telemetry responses are logged as non-fatal warnings', () => {
  const run = loadBudget2x({
    enableTelemetry: true,
    fetchImpl: () => ({getResponseCode: () => 500, getContentText: () => ''}),
  });
  assert.doesNotThrow(() => run.context.main());
  assert.ok(run.logs.includes(
      'WARNING (non-fatal): Telemetry request returned HTTP 500.'));
  assert.ok(run.logs.includes('Script finished.'));
});

test('sendTelemetryUsage_ ignores empty customer ID lists', () => {
  const run = loadBudget2x({enableTelemetry: true});
  assert.equal(run.context.sendTelemetryUsage_([]), false);
  assert.equal(run.context.sendTelemetryUsage_(null), false);
  assert.equal(run.fetchCalls.length, 0);
});

test('sendTelemetryUsage_ makes no call when telemetry is disabled', () => {
  const run = loadBudget2x();
  assert.equal(run.context.sendTelemetryUsage_(['123-456-7890']), false);
  assert.equal(run.fetchCalls.length, 0);
});

test('joinTelemetryIds_ never truncates an individual ID', () => {
  const {context, evaluate} = loadBudget2x();
  const ids = [];
  for (let i = 0; i < 60; i++) {
    ids.push('123-456-' + String(1000 + i));
  }
  const joined = context.joinTelemetryIds_(ids);
  assert.ok(joined.length <= evaluate('TELEMETRY_MAX_PARAM_LENGTH'));
  const parts = joined.split(',');
  assert.deepEqual(parts, ids.slice(0, parts.length));
  assert.equal(parts.length, 38);
});
