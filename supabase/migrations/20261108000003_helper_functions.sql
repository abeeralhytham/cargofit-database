-- CARGOFIT migration: helper functions.
-- Role checks; whether a package fits a cargo space and the totals of a
-- request (BR-03); whether a whole request fits a trip (BR-03); who may
-- see a profile or a request (UC-05, UC-07). log_status writes one
-- history row and is not granted to the app.
-- Original schema text follows.
-- =====================================================================
-- 3. HELPER FUNCTIONS
-- =====================================================================

-- True if the logged-in user has the given role and an active account.
create or replace function public.has_role(r user_role)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (select 1 from profiles
                 where id = auth.uid() and role = r and account_status = 'active');
$$;

create or replace function public.is_admin()
returns boolean language sql stable security definer set search_path = public as $$
  select public.has_role('admin');
$$;

-- A box fits a cargo space in some orientation if, after sorting both
-- sets of dimensions, each box side is <= the matching cargo side (BR-03).
create or replace function public.package_fits(l numeric, w numeric, h numeric,
                                               vl numeric, vw numeric, vh numeric)
returns boolean language sql immutable as $$
  select least(l,w,h) <= least(vl,vw,vh)
     and (l+w+h - least(l,w,h) - greatest(l,w,h))
         <= (vl+vw+vh - least(vl,vw,vh) - greatest(vl,vw,vh))
     and greatest(l,w,h) <= greatest(vl,vw,vh);
$$;

-- Totals of one request.
create or replace function public.request_totals(p_request uuid,
  out package_count integer, out total_weight_kg numeric, out total_volume_m3 numeric)
language sql stable security definer set search_path = public as $$
  select coalesce(sum(quantity), 0)::integer,
         coalesce(sum(weight_kg * quantity), 0),
         coalesce(round(sum(length_cm * width_cm * height_cm * quantity) / 1000000.0, 3), 0)
  from packages where request_id = p_request;
$$;

-- Hard compatibility rule between a request and a trip (BR-03).
create or replace function public.request_fits_trip(p_request uuid, p_trip uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (select 1 from packages where request_id = p_request)
     and not exists (
           select 1 from packages p, trips t, vehicles v
           where p.request_id = p_request and t.id = p_trip and v.id = t.vehicle_id
             and not package_fits(p.length_cm, p.width_cm, p.height_cm,
                                  v.cargo_length_cm, v.cargo_width_cm, v.cargo_height_cm))
     and (select total_weight_kg <= t.available_weight_kg
             and total_volume_m3 <= t.available_volume_m3
          from request_totals(p_request), trips t where t.id = p_trip);
$$;

-- Used by RLS on profiles: customers see carriers who sent them offers,
-- and both parties of a confirmed shipment see each other (UC-05, UC-07).
create or replace function public.can_view_profile(p_profile uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1 from offers o join shipment_requests r on r.id = o.request_id
    where (r.customer_id = auth.uid() and o.carrier_id = p_profile)
       or (o.id = r.accepted_offer_id and o.carrier_id = auth.uid()
           and r.customer_id = p_profile));
$$;

-- Request-level access checks used by RLS policies. They are SECURITY DEFINER
-- so the policies on requests, offers and packages do not call each other in a loop.
create or replace function public.can_see_request(p_request uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1 from shipment_requests r
    left join offers o on o.id = r.accepted_offer_id
    where r.id = p_request
      and (r.customer_id = auth.uid()
           or public.is_admin()
           or (public.has_role('carrier') and r.status in ('open', 'offered'))
           or o.carrier_id = auth.uid()));
$$;

create or replace function public.owns_request(p_request uuid, p_only_open boolean default false)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (select 1 from shipment_requests
                 where id = p_request and customer_id = auth.uid()
                   and (not p_only_open or status = 'open'));
$$;

-- Internal: write one history row.
create or replace function public.log_status(p_request uuid, p_status request_status, p_note text default null)
returns void language sql security definer set search_path = public as $$
  insert into status_history (request_id, status, changed_by, note)
  values (p_request, p_status, auth.uid(), p_note);
$$;


