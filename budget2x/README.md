# budget2x for Google Ads

## Description

This script automates the process of updating daily budgets for Google Ads campaigns, particularly Performance Max campaigns, based on data provided in a Google Sheet. It's designed to be run from a Google Ads Manager Account (MCC) and can update budgets for campaigns residing in various sub-MCC accounts linked to the main MCC. The script uses a central "KeySheet" within the Google Sheet to manage which sets of campaigns and their corresponding budgets to process.

## Prerequisites

1.  **Google Ads Manager Account (MCC):** You must have access to an MCC account that is a parent or super-MCC of the accounts containing the campaigns you wish to manage.
2.  **Permissions:** You need adequate permissions within the Google Ads MCC to create, edit, and run Ads Scripts.
3.  **Google Sheet:** A Google Sheet must be prepared to control the script's operations.

## Google Sheet Setup

1.  **Create or Copy the Sheet:** You can create a new Google Sheet or make a copy of the template available here: [Sample budget2x Google Sheet](https://docs.google.com/spreadsheets/d/1tGyQK0kZQlrgdyD9MWwpr3EqarAL29LD222fzMK9_Gk/edit)
2.  **Update Script Variable:** Once you have your Google Sheet, copy its URL. Open the script code and replace the placeholder URL in the `SPREADSHEET_URL` constant with the URL of *your* sheet:
    ```javascript
    const SPREADSHEET_URL = 'YOUR_GOOGLE_SHEET_URL_HERE';
    ```
3.  **Share the Sheet:** Share the Google Sheet with the email address of the user who will be authorizing and running the Ads Script. 'Viewer' access is sufficient as the script only needs to read data.
4.  **"KeySheet" Tab:**
    *   Ensure there is a tab named exactly `KeySheet`.
    *   Set up the first row with the following headers:
        *   **Column A:** `Zone Name` (A descriptive name, e.g., "North America Campaigns")
        *   **Column B:** `MCC` (The Customer ID of the sub-MCC account containing the campaigns for this zone, e.g., 123-456-7890)
        *   **Column C:** `Tab Name` (The exact name of the tab within this spreadsheet that contains the campaign/budget data)
        *   **Column D:** `Status` (Set to `On` to process this zone/tab. Any other value will cause it to be skipped.)
        *   **Column E:** `Reference` (The starting cell for the data in the data tab, e.g., `B5`)

5.  **Data Tabs:**
    *   For each tab name listed in `KeySheet` (Column C), create a corresponding tab.
    *   In each data tab, structure the data starting from the cell specified in `KeySheet`'s `Reference` column (Column E):
        *   **Reference Column:** Campaign IDs.
        *   **Column to the right of Reference:** New Daily Budget amounts.
        *   **Column to the right of Budget:** Campaign Status (Set to `On` to update this specific campaign's budget. Any other value or empty will skip the row).
    *   Example Data Tab Structure (if Reference is `B5`):
        *   `B5`: Campaign ID
        *   `C5`: New Budget
        *   `D5`: Status (`On`/`Off`)
        *   `B6`: Campaign ID
        *   `C6`: New Budget
        *   `D6`: Status (`On`/`Off`)
        *   ... and so on.

## Script Installation

1.  **Navigate to Scripts:** In your Google Ads MCC, go to "Tools & Settings" (the wrench icon) -> "Bulk Actions" -> "Scripts".
2.  **Create New Script:** Click the blue "+" button to create a new script.
3.  **Name the Script:** Give the script a descriptive name, e.g., "MCC Budget Updater from Sheet".
4.  **Paste Code:** Delete any existing code in the editor and paste the entire provided script code.
5.  **Update Spreadsheet URL:** Ensure you have updated the `SPREADSHEET_URL` variable in the code to point to your Google Sheet.
6.  **Authorize:** The first time you try to run or preview, you'll be prompted to authorize the script to access your Google Ads data and Google Sheets on your behalf. Follow the prompts.
7.  **Save:** Click "Save".

## Running the Script

*   **Manual Run:**
    *   Click "Preview" to test the script without making actual changes. Check the logs for any errors or unexpected actions.
    *   Click "Run" to execute the script and apply budget changes.
*   **Scheduling:**
    *   In the script editor, click on "Frequency" next to the save button.
    *   Set up a schedule (e.g., Daily, Weekly) as needed. The script will run automatically based on this schedule.

## Important Notes

*   **MCC Level:** This script MUST be installed and run from an MCC account.
*   **Sub-MCC Targeting:** The script switches context to the specific sub-MCC account ID listed in Column B of the `KeySheet` for each active zone.
*   **Campaign Type:** The current version of the `setCampaignBudget` function specifically looks for *Performance Max* campaigns using `AdsApp.performanceMaxCampaigns()`. Budgets for other campaign types will not be updated by this version.
*   **Error Handling:** The script includes logging for common errors such as inability to open the spreadsheet, missing sheets, or invalid cell references. Check the execution logs in the Ads Scripts interface after running.
*   **Idempotency:** If the new budget in the sheet is the same as the campaign's current budget, the script will skip the update for that campaign to save time and API operations.
*   **Telemetry:** Anonymous usage telemetry is disabled (opted out) by default. See [Telemetry and Privacy](#telemetry-and-privacy).

## Telemetry and Privacy

budget2x can send anonymous usage telemetry, which helps the team that maintains budget2x understand how often it is used. **Telemetry is disabled (opted out) by default**: with the default configuration the script never makes a telemetry network request.

When you opt in, the telemetry data is collected and processed in accordance with the [Google Privacy Policy](https://policies.google.com/privacy).

### Opting in and out

*   **Opt in:** set `const ENABLE_TELEMETRY = true;` in the `--- SCRIPT CONFIGURATION ---` section at the top of `budget2x.js`.
*   **Opt out again:** set it back to `const ENABLE_TELEMETRY = false;` (the default).

### What is sent when you opt in

Only after a live run (never a Preview) that successfully changed at least one campaign budget, the script sends a single `SOLUTION_USAGE` event with the [GA4 Measurement Protocol](https://developers.google.com/analytics/devguides/collection/protocol/ga4) using `UrlFetchApp`. The request-level `non_personalized_ads` flag is always set to `true`, which tells Google not to use the event for personalized ads. The event only contains:

*   a random, anonymous identifier (`client_id`) and a random event ID (`external_event_id`): new UUIDs generated for every event that cannot be linked to you or your accounts;
*   the solution name (`app`: `Budget2X`), the event type (`SOLUTION_USAGE`), the static label `budget2x_ads_script` and `is_agent_event: false`;
*   the Google Ads Customer IDs of the accounts whose budgets were updated, in the hyphenated `XXX-XXX-XXXX` format (`th_google_ads_customer_id`).

### What is never sent

*   No personally identifiable information (PII): no email addresses, user names or credentials.
*   No campaign names, campaign IDs or budget amounts.
*   No spreadsheet URL or spreadsheet contents.

Telemetry is fail-open: any telemetry error is logged as a non-fatal warning and never stops or changes the budget updates. Because the script contains this (disabled by default) telemetry code, the Google Ads authorization prompt may also ask for permission to connect to an external service; no telemetry request is made unless you opt in.

## License and Contributing

This script is licensed under the Apache License, Version 2.0. Please see the `LICENSE` file in the root of this repository for the full license text.

Contributions are welcome! Please see the `CONTRIBUTING.md` file in the root of this repository for guidelines.

## Disclaimer

This is not an officially supported Google product.
