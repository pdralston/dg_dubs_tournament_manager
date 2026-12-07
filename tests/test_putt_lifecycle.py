"""
DG-Putt API tests (Phase 2 fold-in).

Exercises the consolidated /api/putt/* blueprints against the org-aware auth
model: public reads need no auth, writes require a 'putt' director membership,
and delete/audit/archive require 'putt' admin (derived from the org owner
governance role). Uses the shared in-memory SQLite fixtures from conftest.
"""

import pytest


# ── Public reads (no auth) ──────────────────────────────────────────────────

class TestPuttPublicReads:
    def test_players_list_public(self, client):
        r = client.get('/api/putt/players')
        assert r.status_code == 200
        assert r.get_json() == []

    def test_tournaments_list_public(self, client):
        r = client.get('/api/putt/tournaments')
        assert r.status_code == 200
        assert r.get_json() == []

    def test_ace_pot_public(self, client):
        r = client.get('/api/putt/ace-pot')
        assert r.status_code == 200
        assert r.get_json() == []

    def test_seasons_public(self, client):
        r = client.get('/api/putt/seasons')
        assert r.status_code == 200
        assert r.get_json() == []


# ── Auth gating ─────────────────────────────────────────────────────────────

class TestPuttAuthGating:
    def test_create_player_unauthenticated_401(self, client):
        r = client.post('/api/putt/players', json={'player_name': 'A', 'division': 'Am'})
        assert r.status_code == 401

    def test_create_player_director_ok(self, director_client):
        r = director_client.post('/api/putt/players', json={'player_name': 'A', 'division': 'Am'})
        assert r.status_code == 201, r.get_json()

    def test_delete_tournament_director_forbidden(self, director_client):
        # delete_tournament requires putt admin; a director must be 403.
        r = director_client.delete('/api/putt/tournaments/1')
        assert r.status_code == 403

    def test_archive_preview_director_forbidden(self, director_client):
        r = director_client.get('/api/putt/archive/preview')
        assert r.status_code == 403

    def test_archive_preview_admin_ok(self, admin_client):
        r = admin_client.get('/api/putt/archive/preview')
        assert r.status_code == 200
        assert r.get_json()['can_archive'] is False  # no completed tournaments


# ── Player lifecycle ────────────────────────────────────────────────────────

class TestPuttPlayerLifecycle:
    def test_create_list_update_player(self, director_client):
        # Create
        r = director_client.post('/api/putt/players',
                                 json={'player_name': 'Alice', 'division': 'Pro', 'nickname': 'Ace'})
        assert r.status_code == 201
        created = r.get_json()['created']
        assert len(created) == 1
        pid = created[0]['player_id']

        # List reflects creation
        r = director_client.get('/api/putt/players')
        names = {p['player_name'] for p in r.get_json()}
        assert 'Alice' in names

        # Detail
        r = director_client.get(f'/api/putt/players/{pid}')
        assert r.status_code == 200
        body = r.get_json()
        assert body['division'] == 'Pro'
        assert body['nickname'] == 'Ace'

        # Update
        r = director_client.put(f'/api/putt/players/{pid}', json={'division': 'Am'})
        assert r.status_code == 200
        assert r.get_json()['division'] == 'Am'

    def test_duplicate_player_name_rejected(self, director_client):
        director_client.post('/api/putt/players', json={'player_name': 'Bob', 'division': 'Am'})
        r = director_client.post('/api/putt/players', json={'player_name': 'Bob', 'division': 'Am'})
        # All failed, none created -> 400 with errors
        assert r.status_code == 400
        assert 'errors' in r.get_json()

    def test_invalid_division_rejected(self, director_client):
        r = director_client.post('/api/putt/players',
                                 json={'player_name': 'C', 'division': 'Nope'})
        assert r.status_code == 400


# ── Tournament creation + team generation ───────────────────────────────────

class TestPuttTournamentCreation:
    def _make_players(self, director_client, n):
        ids = []
        for i in range(n):
            r = director_client.post('/api/putt/players',
                                     json={'player_name': f'P{i}', 'division': 'Am'})
            assert r.status_code == 201
            ids.append(r.get_json()['created'][0]['player_id'])
        return ids

    def test_create_tournament_generates_teams(self, director_client):
        ids = self._make_players(director_client, 4)
        r = director_client.post('/api/putt/tournaments', json={
            'tournament_date': '2026-05-01',
            'players': [{'player_id': pid, 'bought_ace_pot': False} for pid in ids],
            'ace_pot_per_player': 1.00,
            'buy_in_per_player': 5.00,
        })
        assert r.status_code == 201, r.get_json()
        body = r.get_json()
        assert body['status'] == 'Scheduled'
        # 4 players -> 2 teams
        assert body['teams_generated'] == 2
        assert body['total_teams'] == 2

    def test_create_tournament_requires_two_players(self, director_client):
        ids = self._make_players(director_client, 1)
        r = director_client.post('/api/putt/tournaments', json={
            'tournament_date': '2026-05-01',
            'players': [{'player_id': ids[0]}],
            'ace_pot_per_player': 1.00,
        })
        assert r.status_code == 400

    def test_odd_players_make_ghost_team(self, director_client):
        ids = self._make_players(director_client, 3)
        r = director_client.post('/api/putt/tournaments', json={
            'tournament_date': '2026-05-02',
            'players': [{'player_id': pid} for pid in ids],
            'ace_pot_per_player': 1.00,
        })
        assert r.status_code == 201
        # 3 players -> 1 full team + 1 ghost team = 2 teams
        assert r.get_json()['teams_generated'] == 2

    def test_pending_tournament_lifecycle(self, director_client):
        # Create a Pending tournament, add players, finalize -> Scheduled
        r = director_client.post('/api/putt/tournaments/pending',
                                 json={'tournament_date': '2026-06-01'})
        assert r.status_code == 201
        tid = r.get_json()['tournament_id']
        assert r.get_json()['status'] == 'Pending'

        ids = self._make_players(director_client, 2)
        for pid in ids:
            r = director_client.post(f'/api/putt/tournaments/{tid}/players',
                                     json={'player_id': pid})
            assert r.status_code == 201

        r = director_client.post(f'/api/putt/tournaments/{tid}/finalize', json={})
        assert r.status_code == 200
        assert r.get_json()['status'] == 'Scheduled'


# ── Ace pot ledger (recorded once, at finalize) ─────────────────────────────

class TestPuttAcePotLedger:
    def _pending_with_players(self, director_client, n):
        tid = director_client.post('/api/putt/tournaments/pending',
                                   json={'tournament_date': '2026-07-01'}).get_json()['tournament_id']
        ids = []
        for i in range(n):
            r = director_client.post('/api/putt/players',
                                     json={'player_name': f'AP{i}', 'division': 'Am'})
            pid = r.get_json()['created'][0]['player_id']
            ids.append(pid)
            r = director_client.post(f'/api/putt/tournaments/{tid}/players',
                                     json={'player_id': pid, 'ace_pot_per_player': 2.00})
            assert r.status_code == 201
        return tid, ids

    def _ledger(self, director_client):
        return director_client.get('/api/putt/ace-pot').get_json()

    def test_adding_players_and_toggling_writes_no_ledger_rows(self, director_client):
        tid, ids = self._pending_with_players(director_client, 4)
        for pid in ids[:3]:
            r = director_client.patch(f'/api/putt/tournaments/{tid}/players/{pid}',
                                      json={'bought_ace_pot': True})
            assert r.status_code == 200
        # untoggle one, retoggle another
        director_client.patch(f'/api/putt/tournaments/{tid}/players/{ids[0]}',
                              json={'bought_ace_pot': False})
        assert self._ledger(director_client) == []

    def test_finalize_writes_one_summed_entry(self, director_client):
        tid, ids = self._pending_with_players(director_client, 4)
        for pid in ids[:3]:
            director_client.patch(f'/api/putt/tournaments/{tid}/players/{pid}',
                                  json={'bought_ace_pot': True})
        director_client.patch(f'/api/putt/tournaments/{tid}/players/{ids[0]}',
                              json={'bought_ace_pot': False})
        r = director_client.post(f'/api/putt/tournaments/{tid}/finalize',
                                 json={'ace_pot_per_player': 2.00})
        assert r.status_code == 200
        ledger = self._ledger(director_client)
        assert len(ledger) == 1
        assert float(ledger[0]['amount']) == 4.00  # 2 buy-ins x $2.00

    def test_finalize_with_no_buyins_writes_nothing(self, director_client):
        tid, _ = self._pending_with_players(director_client, 2)
        director_client.post(f'/api/putt/tournaments/{tid}/finalize', json={})
        assert self._ledger(director_client) == []

    def test_removing_player_leaves_ledger_correct(self, director_client):
        tid, ids = self._pending_with_players(director_client, 3)
        for pid in ids:
            director_client.patch(f'/api/putt/tournaments/{tid}/players/{pid}',
                                  json={'bought_ace_pot': True})
        director_client.delete(f'/api/putt/tournaments/{tid}/players/{ids[0]}')
        director_client.post(f'/api/putt/tournaments/{tid}/finalize',
                             json={'ace_pot_per_player': 3.00})
        ledger = self._ledger(director_client)
        assert len(ledger) == 1
        assert float(ledger[0]['amount']) == 6.00  # 2 remaining x $3.00

    def test_toggle_requires_boolean_and_pending(self, director_client):
        tid, ids = self._pending_with_players(director_client, 2)
        r = director_client.patch(f'/api/putt/tournaments/{tid}/players/{ids[0]}', json={})
        assert r.status_code == 400
        director_client.post(f'/api/putt/tournaments/{tid}/finalize', json={})
        r = director_client.patch(f'/api/putt/tournaments/{tid}/players/{ids[0]}',
                                 json={'bought_ace_pot': True})
        assert r.status_code == 404  # no longer Pending

    def test_direct_create_still_writes_one_entry(self, director_client):
        ids = []
        for i in range(3):
            r = director_client.post('/api/putt/players',
                                     json={'player_name': f'D{i}', 'division': 'Am'})
            ids.append(r.get_json()['created'][0]['player_id'])
        r = director_client.post('/api/putt/tournaments', json={
            'tournament_date': '2026-08-01',
            'players': [{'player_id': ids[0], 'bought_ace_pot': True},
                        {'player_id': ids[1], 'bought_ace_pot': True},
                        {'player_id': ids[2]}],
            'ace_pot_per_player': 1.00,
        })
        assert r.status_code == 201
        ledger = self._ledger(director_client)
        assert len(ledger) == 1 and float(ledger[0]['amount']) == 2.00


# ── Org scoping sanity ──────────────────────────────────────────────────────

class TestPuttOrgScoping:
    def test_created_player_is_org_stamped(self, director_client, app, db):
        r = director_client.post('/api/putt/players',
                                 json={'player_name': 'Scoped', 'division': 'Am'})
        assert r.status_code == 201
        from backend.models import PuttPlayer
        from backend.shared.org_context import DEFAULT_ORG_ID
        with app.app_context():
            p = PuttPlayer.query.filter_by(player_name='Scoped').first()
            assert p is not None
            assert p.org_id == DEFAULT_ORG_ID
