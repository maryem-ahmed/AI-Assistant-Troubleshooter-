# Vendor Invoice Payment Policy

## Submitting an Invoice
Vendor invoices are submitted via the Finance Portal under "Accounts Payable > New Invoice".
Required fields: vendor name, PO number (if applicable), amount, due date, and a scanned
copy of the original invoice.

## Approval Workflow
1. Invoice is auto-validated against the matching PO (if one exists).
2. Routed to the relevant department manager for approval.
3. Routed to Finance for final approval and payment scheduling.

Invoices stuck in "waiting_approval" for more than 48 hours should be escalated:
the assistant can re-trigger the approval workflow, which re-notifies the approver
and applies a rule-based fallback if the approver has been unresponsive.

## Late Payment Penalties
Late payments to vendors due to internal processing delays are the company's
liability, not the employee's. Repeated late payments to the same vendor should
be flagged to the AP team lead.
