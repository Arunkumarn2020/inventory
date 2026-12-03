# Kitchen stock

Django inventory website with one owner account. The starting inventory is the 50-item workbook dated 3 December 2026. The original Excel file is separate from the website database.

## How a day closes

The server uses midnight in `INVENTORY_TIME_ZONE` (`Asia/Kolkata` by default). Each new day's opening quantity equals the previous day's **Current** quantity, including any negative balance. Purchased and used quantities reset to zero. The first request after midnight creates the new record automatically and fills in any dates when the site was closed. If today's inventory is open in the browser, it refreshes after midnight. The date picker opens earlier records as read-only snapshots with their original item names and costs.

Click an item name to edit its details. Inline quantities preview the current balance while typing and save on leaving the field. The **Saved to server** status confirms the change was recorded.

## Run locally

Use Python 3.12–3.14. From this folder in PowerShell:

```powershell
py -3.12 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
$env:DJANGO_DEBUG = '1'
& $python manage.py migrate
$password = Read-Host 'Choose the inventory owner password (12+ characters)' -AsSecureString
$env:INVENTORY_OWNER_PASSWORD = [System.Net.NetworkCredential]::new('', $password).Password
& $python manage.py setup_inventory --require-owner
Remove-Item Env:INVENTORY_OWNER_PASSWORD
& $python manage.py runserver 127.0.0.1:8000
```

Open [the local inventory](http://127.0.0.1:8000) to see today's quantities and stock status. Use **Admin** in the upper right to sign in as `inventory`. The manager view includes values, history, CSV export, and **Settings** for adding and removing items. Removed items disappear from today's inventory and future days. Earlier records retain them.

Open public pages update after manager saves, including when a visitor is using stock filters. Updates appear within about two seconds on other devices. Local data is saved in `inventory.sqlite3`. On subsequent runs, set `DJANGO_DEBUG=1` and run the last command. To change the owner password, run `python manage.py changepassword inventory`.

### Bring over edits made in the offline app

Open the original HTML app from the same path and in the same browser profile you used for editing. Use **Website backup** to download all saved days as JSON. On a fresh website database, after running migrations and with the owner password set, pass the backup file to the setup command:

```powershell
& $python manage.py setup_inventory --require-owner --from-backup 'C:\path\to\inventory-backup.json'
```

The import accepts the backup only before inventory is initialized. Keep this file private. Existing browser-only changes, including changes shown in a screenshot, enter the website database through this import.

## Deploy

### Apply the Idly Shop workbook to an existing site

Push the updated project files to Render's linked Git branch and deploy normally. Keep the existing PostgreSQL connection. After deployment, sign in and open **Settings → Apply workbook inventory**. Confirm the change to install the 74 workbook items for the current day. This is a one-time action per database. Earlier days stay readable, and subsequent days carry forward the new catalog. The new stock codes use the `IDLY-` prefix to keep the workbook items distinct from the previous catalog.

To change quantities, click **Edit** in the manager's Stock view, then change the **Purchased** and **Used** cells directly in the table. **Update** saves the entire set of edits, including edited rows hidden by filters. **Cancel** discards the draft. Opening stock is read-only for existing items. The quantity arrows step by 0.001, and the public inventory updates after the save.

The included `render.yaml` defines a Python web service and persistent PostgreSQL database. Put this project folder at the root of a private Git repository, connect it in the Render dashboard as a Blueprint, and enter the owner password in the `INVENTORY_OWNER_PASSWORD` secret field. The Blueprint generates the Django secret and connects the database. Review the web service and database plans in Render before provisioning. [Render’s Django deployment guide](https://render.com/docs/deploy-django)

For a fresh hosted migration of offline edits, make the backup available as a private file before first startup and set `INVENTORY_IMPORT_PATH` to its mounted path. Leave the setting empty to import the workbook data. After the owner account has been created, the initial password environment variable can be removed without resetting the account.

On another Python host, set `DJANGO_SECRET_KEY`, `DATABASE_URL` (PostgreSQL), `DJANGO_ALLOWED_HOSTS` (the site's hostname), and `INVENTORY_OWNER_PASSWORD` for first startup. If the host terminates HTTPS at a trusted proxy that sets `X-Forwarded-Proto`, set `DJANGO_BEHIND_HTTPS_PROXY=1`. Build with `pip install -r requirements.txt && python manage.py collectstatic --noinput`, and start with `bash start.sh`. Set a different `INVENTORY_TIME_ZONE` before going live if your restaurant follows a different local time.

Run the backend checks with `python manage.py test` under the local settings.
