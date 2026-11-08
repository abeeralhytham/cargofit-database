-- CARGOFIT migration: row level security (BR-08).
-- Who can read or change profiles, vehicles, trips, shipment requests,
-- packages, offers, and status history.
-- Original schema text follows.
-- =====================================================================
-- 6. ROW LEVEL SECURITY (BR-08)
-- =====================================================================
alter table public.profiles          enable row level security;
alter table public.vehicles          enable row level security;
alter table public.trips             enable row level security;
alter table public.shipment_requests enable row level security;
alter table public.packages          enable row level security;
alter table public.offers            enable row level security;
alter table public.status_history    enable row level security;

-- profiles
create policy "profiles: read own, related, or admin" on public.profiles for select
  using (id = auth.uid() or public.is_admin() or public.can_view_profile(id));
create policy "profiles: update own" on public.profiles for update
  using (id = auth.uid()) with check (id = auth.uid());

-- vehicles (carrier owns them)
create policy "vehicles: carrier manages own" on public.vehicles for all
  using (carrier_id = auth.uid())
  with check (carrier_id = auth.uid() and public.has_role('carrier'));
create policy "vehicles: admin reads" on public.vehicles for select
  using (public.is_admin());

-- trips (carrier owns them)
create policy "trips: carrier manages own" on public.trips for all
  using (carrier_id = auth.uid())
  with check (carrier_id = auth.uid() and public.has_role('carrier'));
create policy "trips: admin reads" on public.trips for select
  using (public.is_admin());

-- shipment_requests
create policy "requests: read" on public.shipment_requests for select
  using (public.can_see_request(id));
create policy "requests: customer creates" on public.shipment_requests for insert
  with check (customer_id = auth.uid() and public.has_role('customer'));
create policy "requests: customer edits while open" on public.shipment_requests for update
  using (customer_id = auth.uid() and status = 'open')
  with check (customer_id = auth.uid());

-- packages (follow their request)
create policy "packages: read with request" on public.packages for select
  using (public.can_see_request(request_id));
create policy "packages: customer adds while open" on public.packages for insert
  with check (public.owns_request(request_id, true));
create policy "packages: customer edits while open" on public.packages for update
  using (public.owns_request(request_id, true))
  with check (public.owns_request(request_id, true));
create policy "packages: customer deletes while open" on public.packages for delete
  using (public.owns_request(request_id, true));

-- offers
create policy "offers: read" on public.offers for select
  using (carrier_id = auth.uid() or public.is_admin() or public.owns_request(request_id));
create policy "offers: carrier creates" on public.offers for insert
  with check (carrier_id = auth.uid() and public.has_role('carrier'));
create policy "offers: carrier edits pending" on public.offers for update
  using (carrier_id = auth.uid() and status = 'pending')
  with check (carrier_id = auth.uid());

-- status_history (read only for the people involved)
create policy "history: read with request" on public.status_history for select
  using (public.can_see_request(request_id));


