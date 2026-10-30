-- =====================================================================
-- MyCents — 0015: device tokens for FCM push
-- =====================================================================
-- Notifications were stored and readable over the API, but nothing reached
-- the phone's tray: the app only saw them when it was open on the bell.
-- Push needs the address of each installed app — its FCM registration
-- token — and that is all this table holds.
--
-- The token is the key, not (user, token). A token belongs to one install,
-- and when a different account signs in on the same phone the row MOVES to
-- that account. Keyed by the pair, the old account would keep receiving
-- pushes on a phone it is no longer signed in to.
--
-- Additive only: a new table, nothing existing is touched.
-- =====================================================================

begin;

create table if not exists device_tokens (
  token       text primary key,
  user_id     text not null references users(id) on delete cascade,
  platform    text not null default 'android',
  updated_at  timestamptz not null default now()
);

create index if not exists device_tokens_user_idx on device_tokens (user_id);

comment on table device_tokens is
  'FCM registration tokens, one row per app install. Re-registered on every '
  'launch; pruned when FCM reports a token unregistered.';

-- Same posture as every other table (0001): RLS on, no policies, the
-- backend's service role bypasses it.
alter table device_tokens enable row level security;

commit;
