-- CARGOFIT migration: triggers.
-- Sign-up creates a profile and accepts only customer or carrier (UC-01, BR-01).
-- A user cannot change their own role or account status (UC-14, BR-01).
-- A trip must use that carrier's vehicle, stay within its capacity, and
-- not depart in the past (UC-09).
-- A new request needs a pickup date that is not in the past and is logged
-- as open (UC-03).
-- A new offer must fit the chosen trip and moves an open request to offered (UC-12).
-- updated_at is maintained on requests and offers.
-- Original schema text follows.
-- =====================================================================
-- 4. TRIGGERS
-- =====================================================================

-- 4.1 Create a profile when someone signs up (UC-01).
-- The app sends full_name, phone and role in the sign-up metadata.
-- Only 'customer' and 'carrier' are accepted; admins are promoted manually (BR-01).
create or replace function public.handle_new_user()
returns trigger language plpgsql security definer set search_path = public as $$
declare r text := coalesce(new.raw_user_meta_data ->> 'role', 'customer');
begin
  if r not in ('customer', 'carrier') then
    raise exception 'Role must be customer or carrier';
  end if;
  insert into profiles (id, full_name, phone, role)
  values (new.id,
          coalesce(new.raw_user_meta_data ->> 'full_name', ''),
          coalesce(new.raw_user_meta_data ->> 'phone', ''),
          r::user_role);
  return new;
end $$;

create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();

-- 4.2 Users cannot change their own role or account status (UC-14, BR-01).
create or replace function public.protect_profile_fields()
returns trigger language plpgsql as $$
begin
  if auth.uid() is not null and not public.is_admin()
     and (new.role <> old.role or new.account_status <> old.account_status) then
    raise exception 'Only an administrator can change role or account status';
  end if;
  return new;
end $$;

create trigger profiles_protect before update on public.profiles
  for each row execute function public.protect_profile_fields();

-- 4.3 Trip validation (UC-09 step 7).
create or replace function public.validate_trip()
returns trigger language plpgsql security definer set search_path = public as $$
declare v vehicles;
begin
  select * into v from vehicles where id = new.vehicle_id;
  if v.carrier_id <> new.carrier_id then
    raise exception 'Vehicle does not belong to this carrier';
  end if;
  if new.available_weight_kg > v.max_payload_kg then
    raise exception 'Available weight exceeds the vehicle payload';
  end if;
  if new.available_volume_m3 >
     v.cargo_length_cm * v.cargo_width_cm * v.cargo_height_cm / 1000000.0 then
    raise exception 'Available volume exceeds the vehicle cargo space';
  end if;
  if tg_op = 'INSERT' and new.departure_date < current_date then
    raise exception 'Departure date is in the past';
  end if;
  return new;
end $$;

create trigger trips_validate before insert or update on public.trips
  for each row execute function public.validate_trip();

-- 4.4 New request: validate date and log 'open' (UC-03 step 7–8).
create or replace function public.on_request_created()
returns trigger language plpgsql security definer set search_path = public as $$
begin
  if new.preferred_pickup_date < current_date then
    raise exception 'Preferred pickup date is in the past';
  end if;
  insert into status_history (request_id, status, changed_by) values (new.id, 'open', auth.uid());
  return new;
end $$;

create trigger requests_created after insert on public.shipment_requests
  for each row execute function public.on_request_created();

-- 4.5 New offer: validate it and move the request to 'offered' (UC-12 steps 5–6).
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
  if r.status = 'open' then
    update shipment_requests set status = 'offered', updated_at = now() where id = r.id;
    insert into status_history (request_id, status, changed_by) values (r.id, 'offered', auth.uid());
  end if;
  return new;
end $$;

create trigger offers_created before insert on public.offers
  for each row execute function public.on_offer_created();

-- 4.6 Keep updated_at current.
create or replace function public.touch_updated_at()
returns trigger language plpgsql as $$
begin new.updated_at := now(); return new; end $$;

create trigger requests_touch before update on public.shipment_requests
  for each row execute function public.touch_updated_at();
create trigger offers_touch before update on public.offers
  for each row execute function public.touch_updated_at();


