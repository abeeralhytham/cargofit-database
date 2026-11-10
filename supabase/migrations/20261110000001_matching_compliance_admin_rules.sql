-- CARGOFIT migration: matching, Saudi compliance, and admin rules.
-- Do not edit the earlier migrations. This file adds the rules below.
--
-- Rule 0 — Business constants, in one place so they are easy to change.
--   match_date_window_days() = 3, default_match_radius_km() = 100,
--   late_cancellation_hours() = 24.
--   Use case: the matching, offer, and cancellation checks below.
--
-- Rule 1 — Saudi cities reference table.
--   public.cities and city_distance_km (Haversine, no extension).
--   Use case: radius matching. The city text columns on trips and
--   shipment requests are not changed.
--
-- Rule 2 — UC-09 / UC-11 radius and date matching.
--   A trip stores an origin radius and a destination radius.
--   request_matches_trip applies those radii and the date window.
--   compatible_requests returns deadhead kilometres instead of route_rank.
--
-- Rule 3 — UC-12 offers follow the same route and date rules, and the
--   carrier's licence must already be verified.
--
-- Rule 4 — Saudi compliance: carrier licence (TGA).
--   Licence columns on profiles. A carrier may send license_number at
--   sign-up. set_license_verification is admin-only.
--   license_verified_by references profiles(id) on delete set null.
--
-- Rule 5 — Saudi compliance: electronic transport document.
--   set_transport_document is the carrier of the accepted offer, and only
--   while the shipment is confirmed or picked_up. The number is not
--   required before the status can advance (MVP).
--
-- Rule 6 — UC-14 suspension.
--   set_account_status is unchanged: an administrator can always suspend.
--   admin_remove_carrier returns a confirmed shipment to open and gives
--   the reserved capacity back, so a carrier can be taken off one load
--   without blocking the loads they are already moving.
--
-- Rule 7 — UC-04 / UC-15 cancellation.
--   The customer or an administrator may cancel only open, offered, or
--   confirmed. Nobody can cancel after pickup. late_cancellation is set
--   when a confirmed pickup is inside late_cancellation_hours().
--   Capacity is returned to the trip only when the status was confirmed.
--
-- Rule 8 — Safe retries for status updates.
--   advance_shipment_status(p_request, p_expected) changes nothing when
--   the stored status is no longer the status the app is showing.
--
-- Rule 9 — UC-15 admin fallback when the carrier stops updating.
--   admin_advance_status uses the same forward steps and the same
--   expected-status check, and writes an admin note into the history.
-- =====================================================================


-- ---------------------------------------------------------------------
-- Rule 0. Constants
-- ---------------------------------------------------------------------

create or replace function public.match_date_window_days()
returns integer language sql immutable security definer set search_path = public as $$
  select 3;
$$;

create or replace function public.default_match_radius_km()
returns numeric language sql immutable security definer set search_path = public as $$
  select 100::numeric;
$$;

create or replace function public.late_cancellation_hours()
returns integer language sql immutable security definer set search_path = public as $$
  select 24;
$$;


-- ---------------------------------------------------------------------
-- Rule 1. Cities
-- ---------------------------------------------------------------------

create table public.cities (
  id      serial primary key,
  name_en text not null unique,
  name_ar text not null,
  lat     double precision not null,
  lng     double precision not null
);

alter table public.cities enable row level security;

-- Apps may read. They may not insert, update, or delete.
revoke all on table public.cities from anon, authenticated, public;
grant select on table public.cities to authenticated;
grant select on table public.cities to service_role;
revoke all on sequence public.cities_id_seq from anon, authenticated, public;

create policy "cities: authenticated reads" on public.cities
  for select to authenticated
  using (true);

insert into public.cities (name_en, name_ar, lat, lng) values
  ('Riyadh',         'الرياض',         24.7136, 46.6753),
  ('Jeddah',         'جدة',            21.4858, 39.1925),
  ('Makkah',         'مكة المكرمة',    21.3891, 39.8579),
  ('Madinah',        'المدينة المنورة', 24.5247, 39.5692),
  ('Dammam',         'الدمام',         26.4207, 50.0888),
  ('Khobar',         'الخبر',          26.2172, 50.1971),
  ('Dhahran',        'الظهران',        26.2361, 50.0393),
  ('Jubail',         'الجبيل',         27.0174, 49.6225),
  ('Hofuf',          'الهفوف',         25.3800, 49.5880),
  ('Taif',           'الطائف',         21.2703, 40.4158),
  ('Yanbu',          'ينبع',           24.0890, 38.0618),
  ('Al Kharj',       'الخرج',          24.1556, 47.3120),
  ('Buraidah',       'بريدة',          26.3260, 43.9750),
  ('Unaizah',        'عنيزة',          26.0843, 43.9935),
  ('Hail',           'حائل',           27.5114, 41.7208),
  ('Tabuk',          'تبوك',           28.3835, 36.5662),
  ('Abha',           'أبها',           18.2164, 42.5053),
  ('Khamis Mushait', 'خميس مشيط',      18.3000, 42.7333),
  ('Jazan',          'جازان',          16.8892, 42.5511),
  ('Najran',         'نجران',          17.5656, 44.2289),
  ('Al Baha',        'الباحة',         20.0129, 41.4677),
  ('Arar',           'عرعر',           30.9753, 41.0381),
  ('Sakaka',         'سكاكا',          29.9697, 40.2064);


-- Equal names (case-insensitive, trimmed) are 0 km even when the city is
-- not in the table. A name that is missing, or a null argument, returns null.
-- Earth radius is 6371 km. Built-in functions only.
create or replace function public.city_distance_km(a text, b text)
returns numeric language sql stable security definer set search_path = public as $$
  select case
    when lower(trim(a)) = lower(trim(b)) then 0::numeric
    else (
      select (
        6371.0 * 2 * asin(least(1.0, sqrt(
          power(sin(radians(c2.lat - c1.lat) / 2), 2)
          + cos(radians(c1.lat)) * cos(radians(c2.lat))
            * power(sin(radians(c2.lng - c1.lng) / 2), 2)
        )))
      )::numeric
      from cities c1
      join cities c2
        on lower(trim(c1.name_en)) = lower(trim(a))
       and lower(trim(c2.name_en)) = lower(trim(b))
    )
  end;
$$;


-- ---------------------------------------------------------------------
-- Rule 2. Trip radius, route match, compatible requests
-- ---------------------------------------------------------------------

alter table public.trips
  add column origin_radius_km numeric not null
    default public.default_match_radius_km()
    constraint trips_origin_radius_km_range check (origin_radius_km between 0 and 300),
  add column destination_radius_km numeric not null
    default public.default_match_radius_km()
    constraint trips_destination_radius_km_range check (destination_radius_km between 0 and 300);

-- True only when both cities fall inside that trip's radius and the
-- preferred pickup date is on the departure date or up to
-- match_date_window_days() before it. A null distance is not a match.
create or replace function public.request_matches_trip(p_request uuid, p_trip uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1
    from shipment_requests r
    join trips t on t.id = p_trip
    where r.id = p_request
      and public.city_distance_km(r.pickup_city, t.origin_city) <= t.origin_radius_km
      and public.city_distance_km(r.destination_city, t.destination_city) <= t.destination_radius_km
      and r.preferred_pickup_date between (t.departure_date - public.match_date_window_days())
                                      and t.departure_date
  );
$$;

-- Return type changes (route_rank is replaced by two deadhead columns),
-- so the previous function has to be dropped before it is created again.
drop function public.compatible_requests(uuid);

create or replace function public.compatible_requests(p_trip uuid)
returns table (
  request_id uuid, pickup_city text, destination_city text, preferred_pickup_date date,
  package_count integer, total_weight_kg numeric, total_volume_m3 numeric,
  pickup_deadhead_km numeric, destination_deadhead_km numeric,
  days_from_departure integer, offer_sent boolean)
language plpgsql stable security definer set search_path = public as $$
declare t trips;
begin
  select * into t from trips where id = p_trip and carrier_id = auth.uid() and status = 'active';
  if not found or not has_role('carrier') then
    raise exception 'Trip not found';
  end if;
  return query
    select x.id, x.pickup_city, x.destination_city, x.preferred_pickup_date,
           x.package_count, x.total_weight_kg, x.total_volume_m3,
           x.pickup_km, x.destination_km, x.gap, x.sent
    from (
      select r.id, r.pickup_city, r.destination_city, r.preferred_pickup_date,
             tot.package_count, tot.total_weight_kg, tot.total_volume_m3,
             round(public.city_distance_km(r.pickup_city, t.origin_city), 1) as pickup_km,
             round(public.city_distance_km(r.destination_city, t.destination_city), 1) as destination_km,
             abs(r.preferred_pickup_date - t.departure_date) as gap,
             exists (select 1 from offers o where o.request_id = r.id
                     and o.carrier_id = auth.uid() and o.status = 'pending') as sent
      from shipment_requests r
      cross join lateral request_totals(r.id) tot
      where r.status in ('open', 'offered')
        and public.request_matches_trip(r.id, t.id)
        and public.request_fits_trip(r.id, t.id)
    ) x
    order by (x.pickup_km + x.destination_km), x.gap, x.preferred_pickup_date;
end $$;


-- ---------------------------------------------------------------------
-- Rule 4. Licence columns and sign-up (the offer check below reads them)
-- ---------------------------------------------------------------------

alter table public.profiles
  add column license_number text,
  add column license_verified_at timestamptz,
  add column license_verified_by uuid references public.profiles (id) on delete set null;

create or replace function public.handle_new_user()
returns trigger language plpgsql security definer set search_path = public as $$
declare r text := coalesce(new.raw_user_meta_data ->> 'role', 'customer');
begin
  if r not in ('customer', 'carrier') then
    raise exception 'Role must be customer or carrier';
  end if;
  insert into profiles (id, full_name, phone, role, license_number)
  values (new.id,
          coalesce(new.raw_user_meta_data ->> 'full_name', ''),
          coalesce(new.raw_user_meta_data ->> 'phone', ''),
          r::user_role,
          case
            when r = 'carrier' then nullif(trim(new.raw_user_meta_data ->> 'license_number'), '')
            else null
          end);
  return new;
end $$;

create or replace function public.protect_profile_fields()
returns trigger language plpgsql security definer set search_path = public as $$
begin
  if auth.uid() is not null and not public.is_admin() then
    if new.role <> old.role or new.account_status <> old.account_status then
      raise exception 'Only an administrator can change role or account status';
    end if;
    if new.license_verified_at is distinct from old.license_verified_at
       or new.license_verified_by is distinct from old.license_verified_by then
      raise exception 'Only an administrator can change licence verification';
    end if;
    if old.license_verified_at is not null
       and new.license_number is distinct from old.license_number then
      raise exception 'Licence number cannot be changed after verification';
    end if;
  end if;
  return new;
end $$;


-- ---------------------------------------------------------------------
-- Rule 3. Offers must match the route and date, and the licence
-- ---------------------------------------------------------------------

create or replace function public.on_offer_created()
returns trigger language plpgsql security definer set search_path = public as $$
declare r shipment_requests;
begin
  select * into r from shipment_requests where id = new.request_id for update;
  if r.status not in ('open', 'offered') then
    raise exception 'This request is no longer accepting offers';
  end if;
  if not exists (select 1 from trips where id = new.trip_id
                 and carrier_id = new.carrier_id and status = 'active') then
    raise exception 'Trip not found or not active';
  end if;
  if not request_fits_trip(new.request_id, new.trip_id) then
    raise exception 'This request does not fit the selected trip';
  end if;
  if new.proposed_pickup_at < now() then
    raise exception 'Pickup time is in the past';
  end if;
  if not public.request_matches_trip(new.request_id, new.trip_id) then
    raise exception 'This request does not match the route and date of the selected trip';
  end if;
  if not exists (select 1 from profiles
                 where id = new.carrier_id and license_verified_at is not null) then
    raise exception 'Your licence is pending verification';
  end if;
  if r.status = 'open' then
    update shipment_requests set status = 'offered', updated_at = now() where id = r.id;
    insert into status_history (request_id, status, changed_by) values (r.id, 'offered', auth.uid());
  end if;
  return new;
end $$;

create or replace function public.set_license_verification(p_user uuid, p_verified boolean)
returns void language plpgsql security definer set search_path = public as $$
declare p profiles;
begin
  if not public.is_admin() then
    raise exception 'Not allowed';
  end if;
  select * into p from profiles where id = p_user for update;
  if not found then
    raise exception 'User not found';
  end if;
  if p.role <> 'carrier' or nullif(trim(p.license_number), '') is null then
    raise exception 'Only a carrier with a licence number can be verified';
  end if;
  if p_verified then
    update profiles
      set license_verified_at = now(),
          license_verified_by = auth.uid()
      where id = p_user;
  else
    update profiles
      set license_verified_at = null,
          license_verified_by = null
      where id = p_user;
  end if;
end $$;


-- ---------------------------------------------------------------------
-- Rules 5 and 7. Transport document and cancellation columns
-- ---------------------------------------------------------------------

alter table public.shipment_requests
  add column transport_document_no text,
  add column late_cancellation boolean not null default false;

create or replace function public.set_transport_document(p_request uuid, p_number text)
returns void language plpgsql security definer set search_path = public as $$
declare r shipment_requests;
begin
  select * into r from shipment_requests where id = p_request for update;
  if not found or not exists (select 1 from offers
                              where id = r.accepted_offer_id and carrier_id = auth.uid()) then
    raise exception 'Shipment not found';
  end if;
  if coalesce(trim(p_number), '') = '' then
    raise exception 'Transport document number is required';
  end if;
  if r.status not in ('confirmed', 'picked_up') then
    raise exception 'A transport document can only be set while the shipment is confirmed or picked up';
  end if;
  update shipment_requests
    set transport_document_no = trim(p_number)
    where id = r.id;
end $$;


-- ---------------------------------------------------------------------
-- Rule 6. Remove the carrier from one confirmed shipment
-- ---------------------------------------------------------------------

create or replace function public.admin_remove_carrier(p_request uuid, p_reason text)
returns void language plpgsql security definer set search_path = public as $$
declare r shipment_requests; o offers; tot record;
begin
  if not public.is_admin() then
    raise exception 'Not allowed';
  end if;
  if coalesce(trim(p_reason), '') = '' then
    raise exception 'A reason is required';
  end if;
  select * into r from shipment_requests where id = p_request for update;
  if not found then
    raise exception 'Request not found';
  end if;
  if r.status <> 'confirmed' then
    raise exception 'Only a confirmed shipment can have its carrier removed';
  end if;
  if r.accepted_offer_id is null then
    raise exception 'Request not found';
  end if;
  select * into o from offers where id = r.accepted_offer_id for update;
  if not found then
    raise exception 'Request not found';
  end if;
  select * into tot from request_totals(r.id);
  perform 1 from trips where id = o.trip_id for update;
  update offers set status = 'rejected' where id = o.id;
  update trips
    set available_weight_kg = available_weight_kg + tot.total_weight_kg,
        available_volume_m3 = available_volume_m3 + tot.total_volume_m3
    where id = o.trip_id;
  update shipment_requests
    set accepted_offer_id = null, status = 'open'
    where id = r.id;
  perform log_status(r.id, 'open', 'Carrier removed: ' || trim(p_reason));
end $$;


-- ---------------------------------------------------------------------
-- Rule 7. Cancellation
-- ---------------------------------------------------------------------

create or replace function public.cancel_request(p_request uuid, p_reason text default null)
returns void language plpgsql security definer set search_path = public as $$
declare
  r shipment_requests;
  o offers;
  tot record;
  admin boolean := is_admin();
  late boolean := false;
begin
  select * into r from shipment_requests where id = p_request for update;
  if not found then raise exception 'Request not found'; end if;

  if r.status in ('picked_up', 'in_transit') then
    raise exception 'The shipment has already been picked up';
  end if;
  if r.status in ('delivered', 'cancelled') then
    raise exception 'This shipment cannot be cancelled';
  end if;

  if admin then
    if r.status not in ('open', 'offered', 'confirmed') then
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

  -- Capacity comes back only from a confirmed shipment. A pickup sooner
  -- than late_cancellation_hours() is recorded as a late cancellation.
  if r.status = 'confirmed' and r.accepted_offer_id is not null then
    select * into o from offers where id = r.accepted_offer_id;
    if found then
      if o.proposed_pickup_at < now() + make_interval(hours => public.late_cancellation_hours()) then
        late := true;
      end if;
      select * into tot from request_totals(r.id);
      update trips
        set available_weight_kg = available_weight_kg + tot.total_weight_kg,
            available_volume_m3 = available_volume_m3 + tot.total_volume_m3
        where id = o.trip_id;
    end if;
  end if;

  update shipment_requests
    set status = 'cancelled', cancel_reason = p_reason, cancelled_by = auth.uid(),
        late_cancellation = late
    where id = r.id;
  perform log_status(r.id, 'cancelled', p_reason);
end $$;


-- ---------------------------------------------------------------------
-- Rules 8 and 9. Expected status, and the admin fallback
-- ---------------------------------------------------------------------

drop function public.advance_shipment_status(uuid);

create or replace function public.advance_shipment_status(p_request uuid, p_expected request_status)
returns request_status language plpgsql security definer set search_path = public as $$
declare r shipment_requests; nxt request_status;
begin
  select * into r from shipment_requests where id = p_request for update;
  if not found or not exists (select 1 from offers where id = r.accepted_offer_id
                                and carrier_id = auth.uid()) then
    raise exception 'Shipment not found';
  end if;
  if r.status <> p_expected then
    raise exception 'Status already updated';
  end if;
  nxt := case r.status when 'confirmed'  then 'picked_up'::request_status
                       when 'picked_up'  then 'in_transit'::request_status
                       when 'in_transit' then 'delivered'::request_status end;
  if nxt is null then raise exception 'No further status change is allowed'; end if;
  update shipment_requests set status = nxt where id = r.id;
  perform log_status(r.id, nxt);
  return nxt;
end $$;

create or replace function public.admin_advance_status(p_request uuid, p_expected request_status, p_note text)
returns request_status language plpgsql security definer set search_path = public as $$
declare r shipment_requests; nxt request_status;
begin
  if not public.is_admin() then
    raise exception 'Not allowed';
  end if;
  if coalesce(trim(p_note), '') = '' then
    raise exception 'A note is required';
  end if;
  select * into r from shipment_requests where id = p_request for update;
  if not found then
    raise exception 'Shipment not found';
  end if;
  if r.status <> p_expected then
    raise exception 'Status already updated';
  end if;
  nxt := case r.status when 'confirmed'  then 'picked_up'::request_status
                       when 'picked_up'  then 'in_transit'::request_status
                       when 'in_transit' then 'delivered'::request_status end;
  if nxt is null then raise exception 'No further status change is allowed'; end if;
  update shipment_requests set status = nxt where id = r.id;
  perform log_status(r.id, nxt, 'Updated by admin: ' || trim(p_note));
  return nxt;
end $$;


-- ---------------------------------------------------------------------
-- Grants
-- New functions are executable by PUBLIC until revoked. Migration 0007
-- already did this for the functions that existed then. Replaced
-- functions with the same signature keep the grants they already have.
-- ---------------------------------------------------------------------

revoke all on function public.match_date_window_days() from anon, public;
revoke all on function public.default_match_radius_km() from anon, public;
revoke all on function public.late_cancellation_hours() from anon, public;
revoke all on function public.city_distance_km(text, text) from anon, public;
revoke all on function public.request_matches_trip(uuid, uuid) from anon, public;
revoke all on function public.compatible_requests(uuid) from anon, public;
revoke all on function public.set_license_verification(uuid, boolean) from anon, public;
revoke all on function public.set_transport_document(uuid, text) from anon, public;
revoke all on function public.admin_remove_carrier(uuid, text) from anon, public;
revoke all on function public.advance_shipment_status(uuid, request_status) from anon, public;
revoke all on function public.admin_advance_status(uuid, request_status, text) from anon, public;

grant execute on function
  public.match_date_window_days(),
  public.default_match_radius_km(),
  public.late_cancellation_hours(),
  public.city_distance_km(text, text),
  public.request_matches_trip(uuid, uuid),
  public.compatible_requests(uuid),
  public.set_license_verification(uuid, boolean),
  public.set_transport_document(uuid, text),
  public.admin_remove_carrier(uuid, text),
  public.advance_shipment_status(uuid, request_status),
  public.admin_advance_status(uuid, request_status, text)
  to authenticated;
