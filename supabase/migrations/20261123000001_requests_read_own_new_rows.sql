-- A customer creating a request asks for the new row back in the same call
-- (insert ... returning). The read policy only called can_see_request(id),
-- which looks the request up in shipment_requests and cannot see a row that
-- is still being inserted, so the insert failed. Checking the owner column
-- first lets the customer read their own new row. Everyone else is still
-- checked by can_see_request exactly as before.

drop policy if exists "requests: read" on public.shipment_requests;

create policy "requests: read" on public.shipment_requests for select
  using (customer_id = auth.uid() or public.can_see_request(id));