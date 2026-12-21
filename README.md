# Noble Field Ledger 2026

Passcode-locked GitHub Pages site for Noble contractor pay, plus the office-PC
scripts that download ClockShark, build the Field Ledger week, and run Monday
payroll.

- Live: https://kellynoble26.github.io/noble-field-ledger/
- Only the encrypted `index.html` is published. `.nojekyll` stays next to it.
- Payroll rules stay on the office PC in `%LOCALAPPDATA%\NobleMgrChecks`
  (`payroll.json` and `rates.json`). `NOBLE_MGR_HOME` overrides that folder.
- ClockShark reports default to
  `C:\Users\kelly\OneDrive\Documents\ClockShark Weekly Time Reports`.
  `NOBLE_MGR_CONFIG` still overrides the report folder when it is set.

## Office PC

Clone or pull this repo to `C:\Users\kelly\NobleOfficeMgr\noble-field-ledger`.

```bat
cd /d C:\Users\kelly\NobleOfficeMgr\noble-field-ledger
py -3 tools\run_payroll.py --help
py -3 tools\run_payroll.py --check
py -3 tools\run_payroll.py clockshark-sunday --live
py -3 tools\run_payroll.py field-ledger --live
py -3 tools\run_payroll.py payroll --live
```

`--check` is read-only. It confirms the sealed page, `.nojekyll`, the
`NobleMgrChecks` folder, and optional packages. It does not print a passcode
or password.

Dry run is the default. `--live` writes the OneDrive reports. If the existing
`config.json` still has `"dryRun": true`, a `--live` run stays dry.

Windows Credential Manager targets are unchanged:

- `NobleMgrChecks-ClockShark`
- `NobleMgrChecks-ClockShark-Code`
- `NobleMgrChecks-FieldLedger`

`FIELD_LEDGER_PASSCODE` is used only when that Field Ledger target is empty.

Copy `config\payroll.example.json` to `%LOCALAPPDATA%\NobleMgrChecks\payroll.json`
only when setting up a new PC. An existing `payroll.json` and `rates.json` stay
where they are.

## Tests

```bat
py -3 -m unittest discover -s tools\tests -v
```

Tests do not open ClockShark, Outlook, or the live site.
