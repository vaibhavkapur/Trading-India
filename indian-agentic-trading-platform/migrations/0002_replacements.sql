-- Amendments are cancel-and-replace (plan section 7): a replacement is a new proposal with its own preview, terms hash
-- and approval, linked to the terminal order it replaces. At most one live replacement per order.
ALTER TABLE workflow.proposals ADD COLUMN replaces_order_id text REFERENCES workflow.orders (order_id);
CREATE UNIQUE INDEX proposals_one_live_replacement ON workflow.proposals (replaces_order_id)
    WHERE replaces_order_id IS NOT NULL AND status IN ('AWAITING_APPROVAL', 'APPROVED', 'CONSUMED');
