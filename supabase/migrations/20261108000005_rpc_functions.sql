-- CARGOFIT migration: RPC functions called by the app.
-- Compatible requests for a trip (UC-10, UC-11), offers on a request (UC-05),
-- accept an offer (UC-06, BR-05), withdraw an offer (UC-12 alternative 6a),
-- reopen a request for editing (UC-04 alternative 5a), cancel (UC-04
-- alternative 5b, UC-15, BR-07), advance shipment status (UC-13, BR-06),
-- suspend or reactivate an account (UC-14), and count active shipments
-- before suspending (UC-14 alternative 5a).
-- Original schema text follows.
-- =====================================================================
-- 5. RPC FUNCTIONS (call from the app with supabase.rpc('name', {...}))
-- =====================================================================

-- UC-10 / UC-11: compatible requests for one of my trips, ranked.
-- route_rank: 0 = same origin and destination, 1 = one city matches, 2 = other.
create or replace function public.compatible_requests(p_trip uuid)
returns table (
  request_id uuid, pickup_city text, destination_city text, preferred_pickup_date date,
  package_count integer, total_weight_kg numeric, total_volume_m3 numeric,
  route_rank integer, days_from_departure integer, offer_sent boolean)
language plpgsql stable security definer set search_path = public as $$
declare t trips;
begin
  select * into t from trips where id = p_trip and carrier_id = auth.uid() and status = 'active';
  if not found or not has_role('carrier') then
    raise exception 'Trip not found';
  end if;
  return query
    select x.* from (
      select r.id, r.pickup_city, r.destination_city, r.preferred_pickup_date,
             tot.package_count, tot.total_weight_kg, tot.total_volume_m3,
             case when r.pickup_city = t.origin_city and r.destination_city = t.destination_city then 0
                  when r.pickup_city = t.origin_city or  r.destination_city = t.destination_city then 1
                  else 2 end as rk,
             abs(r.preferred_pickup_date - t.departure_date) as gap,
             exists (select 1 from offers o where o.request_id = r.id
                     and o.carrier_id = auth.uid() and o.status = 'pending')
      from shipment_requests r
      cross join lateral request_totals(r.id) tot
      where r.status in ('open', 'offered')
        and request_fits_trip(r.id, t.id)
    ) x
    order by x.rk, x.gap, x.preferred_pickup_date;
end $$;

-- UC-05: offers on my request, with carrier name and vehicle type.
create or replace function public.get_offers(p_request uuid)
returns table (offer_id uuid, carrier_name text, carrier_phone text, vehicle_type text,
               price_sar numeric, proposed_pickup_at timestamptz, status offer_status)
language plpgsql stable security definer set search_path = public as $$
begin
  if not exists (select 1 from shipment_requests where id = p_request
                 and (customer_id = auth.uid() or is_admin())) then
    raise exception 'Request not found';
  end if;
  return query
    select o.id, p.full_name, p.phone, v.vehicle_type, o.price_sar, o.proposed_pickup_at, o.status
    from offers o
    join profiles p on p.id = o.carrier_id
    join trips t    on t.id = o.trip_id
    join vehicles v on v.id = t.vehicle_id
    where o.request_id = p_request and o.status in ('pending', 'accepted')
    order by o.price_sar;
end $$;

-- UC-06: accept one offer.
create or replace function public.accept_offer(p_offer uuid)
returns void language plpgsql security definer set search_path = public as $$
declare o offers; r shipment_requests; tot record;
begin
  select * into o from offers where id = p_offer for update;
  if not found then raise exception 'Offer not found'; end if;
  select * into r from shipment_requests where id = o.request_id for update;
  if r.customer_id <> auth.uid() or not has_role('customer') then
    raise exception 'Not allowed';
  end if;
  if o.status <> 'pending' then
    raise exception 'This offer is no longer available';           -- UC-06 alt 4a
  end if;
  if r.status <> 'offered' then
    raise exception 'This request cannot be confirmed now';
  end if;
  perform 1 from trips where id = o.trip_id for update;
  if not request_fits_trip(r.id, o.trip_id) then
    raise exception 'The carrier no longer has enough capacity for this shipment';
  end if;

  select * into tot from request_totals(r.id);
  update offers set status = 'accepted' where id = o.id;
  update offers set status = 'rejected'
    where request_id = r.id and id <> o.id and status = 'pending';                       -- BR-05
  update shipment_requests set status = 'confirmed', accepted_offer_id = o.id where id = r.id;
  update trips set available_weight_kg = available_weight_kg - tot.total_weight_kg,
                   available_volume_m3 = available_volume_m3 - tot.total_volume_m3
    where id = o.trip_id;
  perform log_status(r.id, 'confirmed');
end $$;

-- UC-12 alt 6a: carrier withdraws a pending offer.
create or replace function public.withdraw_offer(p_offer uuid)
returns void language plpgsql security definer set search_path = public as $$
declare o offers;
begin
  select * into o from offers where id = p_offer for update;
  if not found or o.carrier_id <> auth.uid() then raise exception 'Offer not found'; end if;
  if o.status <> 'pending' then raise exception 'Only pending offers can be withdrawn'; end if;
  update offers set status = 'withdrawn' where id = o.id;
  if not exists (select 1 from offers where request_id = o.request_id and status = 'pending') then
    update shipment_requests set status = 'open'
      where id = o.request_id and status = 'offered';
    if found then perform log_status(o.request_id, 'open', 'All offers withdrawn'); end if;
  end if;
end $$;

-- UC-04 alt 5a: customer wants to edit a request that already has offers.
-- Rejects the pending offers and returns the request to 'open' so it can be edited.
create or replace function public.reopen_request(p_request uuid)
returns void language plpgsql security definer set search_path = public as $$
declare r shipment_requests;
begin
  select * into r from shipment_requests where id = p_request for update;
  if not found or r.customer_id <> auth.uid() then raise exception 'Request not found'; end if;
  if r.status <> 'offered' then raise exception 'Only requests with offers can be reopened'; end if;
  update offers set status = 'rejected' where request_id = r.id and status = 'pending';
  update shipment_requests set status = 'open' where id = r.id;
  perform log_status(r.id, 'open', 'Reopened for editing');
end $$;

-- UC-04 alt 5b and UC-15: cancel a request (BR-07).
create or replace function public.cancel_request(p_request uuid, p_reason text default null)
returns void language plpgsql security definer set search_path = public as $$
declare r shipment_requests; o offers; tot record; admin boolean := is_admin();
begin
  select * into r from shipment_requests where id = p_request for update;
  if not found then raise exception 'Request not found'; end if;

  if admin then
    if r.status in ('delivered', 'cancelled') then
      raise exception 'This shipment cannot be cancelled';
    end if;
    if coalesce(trim(p_reason), '') = '' then
      raise exception 'A reason is required';
    end if;
  elsif r.customer_id = auth.uid() then
    if r.status not in ('open', 'offered', 'confirmed') then
      raise exception 'The shipment has already been picked up';
    end if;
  else
    raise exception 'Not allowed';
  end if;

  update offers set status = 'rejected' where request_id = r.id and status = 'pending';

  -- give the reserved capacity back to the trip
  if r.accepted_offer_id is not null then
    select * into o from offers where id = r.accepted_offer_id;
    select * into tot from request_totals(r.id);
    update trips set available_weight_kg = available_weight_kg + tot.total_weight_kg,
                     available_volume_m3 = available_volume_m3 + tot.total_volume_m3
      where id = o.trip_id;
  end if;

  update shipment_requests
    set status = 'cancelled', cancel_reason = p_reason, cancelled_by = auth.uid()
    where id = r.id;
  perform log_status(r.id, 'cancelled', p_reason);
end $$;

-- UC-13: assigned carrier moves the shipment to the next status (BR-06).
create or replace function public.advance_shipment_status(p_request uuid)
returns request_status language plpgsql security definer set search_path = public as $$
declare r shipment_requests; nxt request_status;
begin
  select * into r from shipment_requests where id = p_request for update;
  if not found or not exists (select 1 from offers where id = r.accepted_offer_id
                                and carrier_id = auth.uid()) then
    raise exception 'Shipment not found';
  end if;
  nxt := case r.status when 'confirmed'  then 'picked_up'::request_status
                       when 'picked_up'  then 'in_transit'::request_status
                       when 'in_transit' then 'delivered'::request_status end;
  if nxt is null then raise exception 'No further status change is allowed'; end if;
  update shipment_requests set status = nxt where id = r.id;
  perform log_status(r.id, nxt);
  return nxt;
end $$;

-- UC-14: suspend or reactivate a user.
create or replace function public.set_account_status(p_user uuid, p_status account_status)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not is_admin() then raise exception 'Not allowed'; end if;
  if p_user = auth.uid() then raise exception 'You cannot change your own account status'; end if;
  update profiles set account_status = p_status where id = p_user;
  if not found then raise exception 'User not found'; end if;
end $$;

-- UC-14 alt 5a: number of active shipments, shown before suspending.
create or replace function public.active_shipment_count(p_user uuid)
returns integer language sql stable security definer set search_path = public as $$
  select count(*)::integer from shipment_requests r
  left join offers o on o.id = r.accepted_offer_id
  where public.is_admin()
    and r.status in ('confirmed', 'picked_up', 'in_transit')
    and (r.customer_id = p_user or o.carrier_id = p_user);
$$;


