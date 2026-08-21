# Journal Entry Policy

## Validation Rules
Every journal entry must balance: total debits must equal total credits.
Odoo will reject entries that don't balance with a validation_error status.

## Common Causes of Validation Errors
- Manual entry typos in debit/credit amounts.
- Missing offsetting line for a multi-line entry.
- Wrong account selected (e.g. posting to a closed fiscal period).

Employees should not attempt to force-post an unbalanced entry. The correct fix
is to review the line items and correct the mismatch before resubmitting.
