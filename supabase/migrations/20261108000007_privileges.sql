-- CARGOFIT migration: privileges.
-- anon has no table or function access. authenticated may insert or update
-- only the listed columns, so status changes go through the RPC functions.
-- The closing comments are the original note on how to promote an admin.
-- Original schema text follows.
-- =====================================================================
-- 7. PRIVILEGES
-- Status fields can only change through the RPC functions above, so the
-- app may update only the listed columns directly.
-- =====================================================================
revoke all on all tables in schema public from anon;
revoke all on all functions in schema public from anon, public;

revoke insert, update on public.shipment_requests from authenticated;
grant insert (id, customer_id, pickup_address, pickup_city, pickup_lat, pickup_lng,
              destination_address, destination_city, destination_lat, destination_lng,
              preferred_pickup_date)
  on public.shipment_requests to authenticated;
grant update (pickup_address, pickup_city, pickup_lat, pickup_lng,
              destination_address, destination_city, destination_lat, destination_lng,
              preferred_pickup_date)
  on public.shipment_requests to authenticated;

revoke insert, update on public.offers from authenticated;
grant insert (id, request_id, carrier_id, trip_id, price_sar, proposed_pickup_at)
  on public.offers to authenticated;
grant update (price_sar, proposed_pickup_at) on public.offers to authenticated;

revoke update on public.profiles from authenticated;
grant update (full_name, phone) on public.profiles to authenticated;

revoke insert, update, delete on public.status_history from authenticated;

grant execute on function
  public.compatible_requests(uuid), public.get_offers(uuid), public.accept_offer(uuid),
  public.withdraw_offer(uuid), public.reopen_request(uuid), public.cancel_request(uuid, text),
  public.advance_shipment_status(uuid), public.set_account_status(uuid, account_status),
  public.active_shipment_count(uuid), public.request_totals(uuid),
  public.has_role(user_role), public.is_admin(), public.can_view_profile(uuid),
  public.request_fits_trip(uuid, uuid), public.can_see_request(uuid), public.owns_request(uuid, boolean),
  public.package_fits(numeric, numeric, numeric, numeric, numeric, numeric)
  to authenticated;
revoke execute on function public.log_status(uuid, request_status, text) from authenticated;


-- =====================================================================
-- After running: make yourselves admins
--   1. Supabase → Authentication → Users → Add user (email + password)
--   2. Then run:
--      update public.profiles set role = 'admin', full_name = 'Admin'
--      where id = (select id from auth.users where email = 'admin@example.com');
-- =====================================================================
