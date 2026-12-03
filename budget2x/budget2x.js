/**
 * =============================================================================
 * budget2x for Google Ads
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
 *  This script updates campaign daily budgets based on data from a Google
 *  Sheet.  It uses a master control tab ("KeySheet") to determine which sets of
 *  campaigns to update. This allows for managing budgets across multiple
 *  accounts or logical groups from a single spreadsheet, specifically handling
 *  campaigns located within different sub-MCC accounts accessible from a
 *  parent MCC.
 *
 *  This code is expected to be loaded into the Ads Script portion of Google Ads
 *  for a manager or sub-manager account of multiple MCCs. Look for the scripts
 *  under Tools-->Bulk Actions-->Scripts. Make a new script and cut and paste
 *  this code into that location.
 *
 *  This code uses an associated Google Sheet.
 *  Instructions for the Google Sheet:
 *    1. Set the SPREADSHEET_URL variable below to the URL of your Google Sheet.
 *    2. Create a tab named "KeySheet" or ensure there is a "KeySheet" tab.
 *    3. In "KeySheet", create the following headers in the first row:
 *      - Column A: Zone Name (e.g., "North America Campaigns")
 *      - Column B: MCC (The account ID of the sub-MCC where campaigns reside)
 *      - Column C: Tab Name (The exact name of the tab with budget data)
 *      - Column D: Status (Set to "On" to process this entire tab/zone)
 *      - Column E: Reference (The starting cell of the data, e.g., "B5")
 *    4. For each data tab specified in "KeySheet":
 *      - Ensure the campaign IDs are in the column specified by the "Reference".
 *      - Ensure the corresponding daily budgets are in the column immediately
 *      to the right of the campaign IDs.
 *      - Ensure a status column is immediately to the right of the budget column.
 *      Set this status to "On" to update the budget for that specific campaign row.
 *    5. Ensure that the Google Sheet is shared as 'Viewer' with the person /
 *      entity that activates the script within Google Ads to ensure that the
 *      script has the rights to read the spreadsheet.
 *
 *  There is a sample budget2x Google Sheet here:
 *  https://docs.google.com/sheets/d/1PIxTrwMc3QBhv_1vbjt4B-cNaD7MucmHWk-gzQhhjRA/edit
 *
 *  Telemetry: this script can send anonymous usage telemetry to Google, but
 *  ONLY if you opt in by setting ENABLE_TELEMETRY to true in the SCRIPT
 *  CONFIGURATION section below. Telemetry is disabled by default. When you
 *  opt in, the data is collected and processed in accordance with the Google
 *  Privacy Policy: https://policies.google.com/privacy
 *  See "Telemetry and Privacy" in the budget2x README for details.
 *
 *  @author Mark D. Oliver @mdoliver
 *  @version 1.4 (opt-in anonymous usage telemetry, disabled by default)
 */
// TODO: Replace with your copy of the control sheet for budget2x.
const SPREADSHEET_URL =
    'https://docs.google.com/sheets/d/1PIxTrwMc3QBhv_1vbjt4B-cNaD7MucmHWk-gzQhhjRA/edit';
// --- SCRIPT CONFIGURATION ---
// Anonymous usage telemetry (disabled by default).
// Set to true to opt in to sending anonymous usage events.
const ENABLE_TELEMETRY = false;
// Name of the main control sheet.
const KEY_SHEET_NAME = 'KeySheet';
// Number of header rows in the KeySheet to skip.
const KEY_SHEET_HEADER_ROWS = 1;
// Column positions in KeySheet (0-indexed, e.g., A=0, B=1).
const COL_ZONE_NAME = 0;
const COL_MCC = 1; // Added MCC to retrieve the MCC ID for switching accounts.
const COL_TAB_NAME = 2;
const COL_STATUS = 3;
const COL_REFERENCE = 4;
// --- END CONFIGURATION ---
// --- TELEMETRY SETTINGS (do not modify) ---
// Only used when ENABLE_TELEMETRY is true. Events never contain personal,
// campaign or budget data.
const TELEMETRY_MEASUREMENT_ID = 'G-Z2TKLQZ79K';
const TELEMETRY_API_SECRET = 'S7toNnNZQPWzViq44q_8gg';
const TELEMETRY_APP_NAME = 'Budget2X';
const TELEMETRY_EVENT_NAME = 'SOLUTION_USAGE';
const TELEMETRY_LABEL = 'budget2x_ads_script';
const TELEMETRY_ENDPOINT = 'https://www.google-analytics.com/mp/collect';
// Maximum length of a telemetry parameter value.
const TELEMETRY_MAX_PARAM_LENGTH = 499;
// --- END TELEMETRY SETTINGS ---
/**
 * The main function that orchestrates the budget update process.
 * It reads the KeySheet to determine which tabs to process.
 */
function main() {
    Logger.log('Starting budget update script...');
    let spreadsheet;
    try {
        // Attempt to open the Google Sheet by its URL.
        spreadsheet = SpreadsheetApp.openByUrl(SPREADSHEET_URL);
    } catch (e) {
        // Log a fatal error if the spreadsheet cannot be opened.
        Logger.log('FATAL ERROR: Failed to open spreadsheet. ' +
            'Please check the SPREADSHEET_URL. Details: ' + e);
        return; // Terminate script execution.
    }
    // Get the KeySheet by name.
    const keySheet = spreadsheet.getSheetByName(KEY_SHEET_NAME);
    if (!keySheet) {
        // Log a fatal error if the KeySheet is not found.
        Logger.log('FATAL ERROR: The KeySheet named "' + KEY_SHEET_NAME +
            '" was not found. Terminating script.');
        throw new Error('KeySheet not found.'); // Throw err to halt execution.
    }
    // Get all data from the KeySheet to process configurations.
    const keySheetData = keySheet.getDataRange().getValues();
    // Hyphenated customer IDs (XXX-XXX-XXXX) of the accounts in which at least
    // one campaign budget was updated. Only used for opt-in telemetry.
    const updatedCustomerIds = [];
    // Iterate over each config row in the KeySheet, skipping the header row.
    for (let i = KEY_SHEET_HEADER_ROWS; i < keySheetData.length; i++) {
        const row = keySheetData[i];
        const zoneName = row[COL_ZONE_NAME];
        const mccId = row[COL_MCC]; // Retrieve the MCC ID for the current row.
        const tabName = row[COL_TAB_NAME];
        const status = row[COL_STATUS];
        const reference = row[COL_REFERENCE];
        // If the row is entirely empty, skip to the next row.
        if (!zoneName && !tabName && !reference) {
            continue;
        }
        Logger.log('--------------------------------------------------');
        // Process the row only if its Status is explicitly 'On'.
        if (status && status.toString().trim().toLowerCase() === 'on') {
            // Validate that an MCC ID is provided for 'On' status rows.
            if (!mccId || mccId.toString().trim() === '') {
                Logger.log('Skipping Zone: "' + zoneName + '" | Tab: "' +
                    tabName + '" due to missing MCC ID in KeySheet. ' +
                    'Please ensure Column B (MCC) is populated ' +
                    'for active zones.');
                continue;
            }
            // Log details of the zone being processed, including the MCC ID.
            Logger.log('Processing Zone: "' + zoneName + '" | MCC: "' + mccId +
                '" | Tab: "' + tabName + '"');
            // Call applyBudgetsFromTab, passing the spreadsheet, tab name,
            // reference, and MCC ID. It returns the updated customer IDs.
            const zoneCustomerIds = applyBudgetsFromTab(spreadsheet, tabName,
                reference, mccId.toString().trim());
            // Aggregate the updated accounts across zones without duplicates.
            (zoneCustomerIds || []).forEach(function(customerId) {
                if (updatedCustomerIds.indexOf(customerId) === -1) {
                    updatedCustomerIds.push(customerId);
                }
            });
        } else {
            // Log that the zone is being skipped if its status is not 'On'.
            Logger.log('Skipping Zone: "' + zoneName + '" (Status is "' +
                status + '", not "On").');
        }
    }
    Logger.log('--------------------------------------------------');
    // Opt-in anonymous usage telemetry (disabled by default, fail-open). Only
    // sent when at least one campaign budget was actually updated.
    if (updatedCustomerIds.length > 0) {
        sendTelemetryUsage_(updatedCustomerIds);
    }
    Logger.log('Script finished.');
}
/**
 * Fetches campaign and budget data from a specific tab and applies budgets.
 * This function now handles selecting the correct MCC account before processing
 * the campaigns for that account. It also ensures the script reverts to the
 * original parent account after processing.
 * @param {!GoogleAppsScript.Spreadsheet.Spreadsheet} spreadsheet The sheet.
 * @param {string} tabName The name of the sheet containing campaign budget data.
 * @param {string} startReference The starting cell of the data (e.g., "B5").
 * @param {string} accountIdToSelect The Customer ID of the account (client
 *                 or sub-MCC) to select.
 * @return {!Array<string>} The hyphenated (XXX-XXX-XXXX) customer IDs of the
 *     accounts in which at least one campaign budget was updated.
 */
function applyBudgetsFromTab(spreadsheet, tabName, startReference,
                             accountIdToSelect) {
    const updatedCustomerIds = [];
    const budgetSheet = spreadsheet.getSheetByName(tabName);
    if (!budgetSheet) {
        Logger.log('  -> ERROR: Sheet "' + tabName +
            '" not found. Skipping this zone.');
        return updatedCustomerIds;
    }
    // Validate the starting cell reference.
    let startCell;
    try {
        startCell = budgetSheet.getRange(startReference);
    } catch (e) {
        Logger.log('  -> ERROR: Invalid start reference "' + startReference +
            '" for tab "' + tabName + '". Skipping.');
        return updatedCustomerIds;
    }
    const startRow = startCell.getRow();
    const startCol = startCell.getColumn();
    const lastRow = budgetSheet.getLastRow();
    // If the sheet has no data or no data after our start row, exit.
    if (lastRow < startRow) {
        Logger.log('  -> INFO: No data found on sheet "' + tabName +
            '" starting from row ' + startRow + '.');
        return updatedCustomerIds;
    }
    // Define the range to fetch: from the start cell to the last row,
    // over 3 columns (Campaign ID, New Budget, Campaign Status).
    const numRows = lastRow - startRow + 1;
    const budgetDataRange = budgetSheet.getRange(startRow, startCol,
        numRows, 3);
    const budgetValues = budgetDataRange.getValues();
    Logger.log('  -> Found ' + budgetValues.length +
        ' potential campaign(s) to update on tab "' + tabName + '".');
    // Store a ref. to the original account (the parent MCC running the script)
    // so we can revert to it after processing the child MCC.
    const originalAccount = AdsApp.currentAccount();
    Logger.log('  -> Script is currently running from parent account: '
        + originalAccount.getCustomerId());

    // Clean the account ID by removing hyphens, just to be sure.
    const cleanedAccountId = accountIdToSelect.replace(/-/g, '');

    try {
        const accountIterator =
            AdsManagerApp.accounts().withIds([cleanedAccountId]).get();
        while (accountIterator.hasNext()) {
            const selectedAccount = accountIterator.next();
            AdsManagerApp.select(selectedAccount);
            Logger.log("Successfully got to " + selectedAccount.getName());
            // Tracks whether any campaign budget changed in this account.
            let accountUpdated = false;

            // Iterate over each campaign/budget/status triplet within
            // the selected account.
            for (let i = 0; i < budgetValues.length; i++) {
                let campaignId = budgetValues[i][0];
                const newBudget = budgetValues[i][1];
                const campaignStatus = budgetValues[i][2];
                // Validate that the Campaign ID exists in the row.
                if (!campaignId || campaignId.toString().trim() === '') {
                    Logger.log('  -> SKIPPING row ' + (startRow + i) +
                        ' due to missing Campaign ID.');
                    continue; // Skip rows with no Campaign ID.
                }
                // Check the individual campaign's status before proceeding.
                if (!campaignStatus ||
                    campaignStatus.toString().trim().toLowerCase() !== 'on') {
                    Logger.log('  -> SKIPPING Campaign ID ' + campaignId +
                        ' because its individual status is "' +
                        campaignStatus + '", not "On".');
                    continue;
                }
                // Validate that the new budget is a valid, positive number.
                if (newBudget === '' || isNaN(parseFloat(newBudget)) ||
                    parseFloat(newBudget) <= 0) {
                    Logger.log('  -> SKIPPING Campaign ID ' + campaignId +
                        ' due to invalid budget value: "' + newBudget + '".');
                    continue;
                }
                // Ensure Campaign ID is a string for the API call
                campaignId = campaignId.toString().trim();
                // Set the budget for the individual campaign within the
                // currently selected account. setCampaignBudget operates on
                // the context set by AdsManagerApp.select(selectedAccount).
                if (setCampaignBudget(campaignId, parseFloat(newBudget))) {
                    accountUpdated = true;
                }
            }

            if (accountUpdated) {
                const customerId =
                    formatExternalCustomerId_(selectedAccount.getCustomerId());
                if (customerId &&
                    updatedCustomerIds.indexOf(customerId) === -1) {
                    updatedCustomerIds.push(customerId);
                }
            }
        }
    } finally {
        // Revert to the original (parent MCC) account so that the next zone
        // is selected from the account that runs the script.
        AdsManagerApp.select(originalAccount);
    }
    return updatedCustomerIds;
}
/**
 * Sets the daily budget for a single campaign using its ID.
 * This function now operates on the currently selected account,
 * which is managed by the calling `applyBudgetsFromTab` function.
 * @param {string} id The Campaign ID for which to set the budget.
 * @param {number} newBudget The new daily budget amount to set.
 * @return {boolean} True if the budget of at least one matching campaign was
 *     updated; false if it was unchanged, not found or the update failed.
 */
function setCampaignBudget(id, newBudget) {
    // Use AdsApp.campaigns() to find campaigns of any standard type within
    // the currently selected account. The account context has already been
    // set by applyBudgetsFromTab via selectedAccount.select().

    const campaignIterator =
        AdsApp.performanceMaxCampaigns().withIds([id]).get();

    if (campaignIterator.totalNumEntities() === 0) {
        // Log an error if the campaign is not found in the selected account.
        Logger.log('    -> ERROR: Campaign with ID "' + id +
            '" was not found as a PMAX campaign in the currently ' +
            'selected account (' +
            AdsApp.currentAccount().getCustomerId() + '). ' +
            'giving up');
        return false;
    }

    let budgetUpdated = false;
    while (campaignIterator.hasNext()) {
        const campaign = campaignIterator.next();
        const budget = campaign.getBudget();
        const oldBudget = budget.getAmount();
        // Log the campaign details, including the account it's found in.
        Logger.log('    -> Processing Campaign: "' + campaign.getName() +
            '" (ID: ' + id + ') in account: ' +
            AdsApp.currentAccount().getCustomerId());
        if (oldBudget === newBudget) {
            // Skip update if the new budget is the same as the current one.
            Logger.log('      - SKIPPED: New budget ($' + newBudget +
                ') is the same as the current budget. No change needed.');
            continue;
        }
        Logger.log('      - Old Budget: $' + oldBudget + ' -> New Budget: $' +
            newBudget);
        try {
            // Attempt to set the new budget.
            budget.setAmount(newBudget);
            Logger.log('      - SUCCESS: Budget updated for Campaign ID ' +
                id + '.');
            budgetUpdated = true;
        } catch (err) {
            // Log any errors encountered while setting the budget.
            Logger.log('      - FAILED: Could not set budget for Campaign ID '
                + id + '. Error: ' + err);
        }
    }
    return budgetUpdated;
}
/**
 * Formats a Google Ads customer ID as 'XXX-XXX-XXXX'.
 * Customer IDs are always reported in this hyphenated format (as shown in the
 * Google Ads UI) so that they are never read as numbers.
 * @param {string|number} customerId A customer ID, e.g. '1234567890' or
 *     '123-456-7890'.
 * @return {string} The hyphenated customer ID, or '' if the value is not a
 *     valid 10-digit customer ID.
 */
function formatExternalCustomerId_(customerId) {
    if (customerId === null || customerId === undefined) {
        return '';
    }
    const match = customerId.toString().trim()
        .match(/^(\d{3})[-\s]?(\d{3})[-\s]?(\d{4})$/);
    return match ? match[1] + '-' + match[2] + '-' + match[3] : '';
}
/**
 * Joins IDs with commas while keeping the value within the telemetry
 * parameter length limit. Individual IDs are never truncated.
 * @param {!Array<string>} ids The IDs to join.
 * @return {string} The comma-separated IDs.
 */
function joinTelemetryIds_(ids) {
    let joined = '';
    for (let i = 0; i < ids.length; i++) {
        const candidate = joined ? joined + ',' + ids[i] : ids[i];
        if (candidate.length > TELEMETRY_MAX_PARAM_LENGTH) {
            break;
        }
        joined = candidate;
    }
    return joined;
}
/**
 * Sends one anonymous SOLUTION_USAGE event to Google.
 * Telemetry is opt-in only (ENABLE_TELEMETRY, false by default), is never sent
 * from Preview runs and is fail-open: any error is logged as a non-fatal
 * warning and never interrupts the script. Only random UUIDs, the solution
 * name, a static label and the hyphenated customer IDs of the updated accounts
 * are sent: no personal data, campaign names, budgets or spreadsheet data.
 * @param {!Array<string>} customerIds Hyphenated (XXX-XXX-XXXX) customer IDs
 *     of the accounts whose budgets were updated during this run.
 * @return {boolean} True if the event was accepted (HTTP 2xx), else false.
 */
function sendTelemetryUsage_(customerIds) {
    if (!ENABLE_TELEMETRY || !customerIds || customerIds.length === 0) {
        return false;
    }
    try {
        // Preview runs do not change any budget: never report them.
        if (typeof AdsApp !== 'undefined' && AdsApp.getExecutionInfo &&
            AdsApp.getExecutionInfo().isPreview()) {
            Logger.log('Telemetry: skipped (preview mode).');
            return false;
        }
        const payload = {
            client_id: Utilities.getUuid(),
            non_personalized_ads: true,
            events: [{
                name: TELEMETRY_EVENT_NAME,
                params: {
                    app: TELEMETRY_APP_NAME,
                    is_agent_event: false,
                    non_personalized_ads: false,
                    external_event_id: Utilities.getUuid(),
                    label: TELEMETRY_LABEL,
                    th_google_ads_customer_id: joinTelemetryIds_(customerIds),
                },
            }],
        };
        const url = TELEMETRY_ENDPOINT +
            '?measurement_id=' + encodeURIComponent(TELEMETRY_MEASUREMENT_ID) +
            '&api_secret=' + encodeURIComponent(TELEMETRY_API_SECRET);
        const response = UrlFetchApp.fetch(url, {
            method: 'post',
            contentType: 'application/json',
            payload: JSON.stringify(payload),
            muteHttpExceptions: true,
        });
        const responseCode = response.getResponseCode();
        if (responseCode < 200 || responseCode >= 300) {
            Logger.log('WARNING (non-fatal): Telemetry request returned HTTP ' +
                responseCode + '.');
            return false;
        }
        Logger.log('Telemetry: anonymous usage event sent.');
        return true;
    } catch (e) {
        // Fail-open: telemetry must never stop or change budget updates.
        Logger.log('WARNING (non-fatal): Telemetry could not be sent: ' + e);
        return false;
    }
}
