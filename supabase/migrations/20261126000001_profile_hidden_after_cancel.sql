-- A carrier whose offer was accepted could still read the customer's name
-- and phone after the shipment was cancelled, because accepted_offer_id stays
-- set on a cancelled request. The carrier side now also requires the request
-- to be active (not cancelled). The customer side is unchanged.

create or replace function public.can_view_profile(p_profile uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1 from offers o join shipment_requests r on r.id = o.request_id
    where (r.customer_id = auth.uid() and o.carrier_id = p_profile)
       or (o.id = r.accepted_offer_id and o.carrier_id = auth.uid()
           and r.customer_id = p_profile and r.status <> 'cancelled'));
$$;
