"""4 Dec 2026: przymusowa spłata pożyczek między państwami po 4 okresach budżetowych (game.loan_collection)."""
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch
from sqlalchemy import select, text
from extensions import db
from game.finance_models import StateBudget, StateFinancialAccount
from game.finance_service import _reserve_for_account, calculate_budget
from game.loan_models import StateLoan, LoanMovement, LoanCollection
from game.loans import request_loan, settle_loan, loan_state
from game import loan_collection
from test_game_military import MilitaryFixture, NOW
from test_imf import ImfApprovalTests, create_imf_tables


def create_tables():
    LoanCollection.__table__.create(db.engine, checkfirst=True)


class LoanCollectionRuleTests(MilitaryFixture):
    def setUp(self):
        super().setUp()
        create_tables()
        for name in ('game.loans.game_now', 'game.imf.game_now'):
            clock = patch(name, return_value=NOW); clock.start(); self.addCleanup(clock.stop)
        db.session.execute(text("UPDATE game_state_budgets SET closing_reserve=100 WHERE id=1"))
        db.session.execute(text("INSERT INTO game_state_budgets(id,panstwo_id,game_year,period,closing_reserve) VALUES(2,2,2990,1,200)"))
        for country, reserve in [(1, 100), (2, 200)]:
            db.session.add(StateFinancialAccount(panstwo_id=country, reserve_balance=reserve, last_budget_id=country, last_transaction_sequence=0, created_at=NOW, updated_at=NOW))
        db.session.commit()

    def accepted(self, amount='100'):
        id = request_loan(1, {'lender_id': 2, 'amount': amount, 'request_id': str(uuid4())})
        settle_loan(2, {'action': 'accept', 'loan_id': id})
        db.session.expire_all()
        return db.session.get(StateLoan, id)

    def reserves(self):
        db.session.expire_all()
        return [db.session.get(StateFinancialAccount, id).reserve_balance for id in (1, 2)]

    def test_due_four_budget_periods_after_disbursement(self):
        loan = self.accepted()
        self.assertEqual((loan.start_year, loan.start_period, loan.due_year, loan.due_period), (2990, 1, 2992, 1))   # półrocza przed 3001
        self.assertEqual(loan_collection.due_key((3002, 1)), (3003, 1))
        self.assertEqual(loan_collection.due_amount(db.session, 1, (2991, 2)), 0)
        self.assertEqual(loan_collection.due_amount(db.session, 1, (2992, 1)), 100)
        self.assertEqual(loan_collection.due_amount(db.session, 2, (2992, 1)), 0)    # wierzyciel nic nie spłaca

    def test_imf_and_loans_together_take_at_most_65_percent(self):
        self.assertEqual(loan_collection.collection_amount(Decimal('500'), Decimal('1000')), Decimal('500'))
        self.assertEqual(loan_collection.collection_amount(Decimal('900'), Decimal('1000')), Decimal('650'))
        self.assertEqual(loan_collection.collection_amount(Decimal('900'), Decimal('1000'), Decimal('600')), Decimal('50'))
        self.assertEqual(loan_collection.collection_amount(Decimal('900'), Decimal('1000'), Decimal('650')), Decimal('0'))
        result = calculate_budget(5000000, 1000, '100', 10, 0, {'reserve': 100, 'infrastructure': 0}, share=Decimal('0.5'),
                                  imf_due=Decimal('50'), loan_due=Decimal('1000000'))
        funds = Decimal(100) + result['tax_total']
        self.assertEqual(result['imf_collection'], Decimal('50'))
        self.assertEqual(result['imf_collection'] + result['loan_collection'], (funds * Decimal('0.65')).quantize(Decimal('0.01'), rounding='ROUND_DOWN'))
        self.assertEqual(result['budget_total'], funds - result['imf_collection'] - result['loan_collection'])
        self.assertEqual(sum(result['allocations'].values()), result['budget_total'])
        small = calculate_budget(5000000, 1000, '100', 10, 0, {'reserve': 100, 'infrastructure': 0}, share=Decimal('0.5'), loan_due=Decimal('30'))
        self.assertEqual(small['loan_collection'], Decimal('30'))

    def test_collection_credits_lender_reserve_and_keeps_its_reconciliation(self):
        loan = self.accepted('150')                     # wierzyciel 2 (rezerwa 200) → dłużnik 1
        before = self.reserves()
        borrower_budget = SimpleNamespace(id=1, game_year=2992, period=1)   # budżet dłużnika z okresu terminu
        parts = loan_collection.record(db.session, 1, borrower_budget, Decimal('120'), NOW)
        db.session.commit(); db.session.expire_all()
        self.assertEqual([(p[0].id, p[1]) for p in parts], [(loan.id, Decimal('120'))])
        loan = db.session.get(StateLoan, loan.id)
        self.assertEqual((loan.status, loan.collected, loan.outstanding), ('accepted', Decimal('120'), Decimal('30')))
        after = self.reserves()
        self.assertEqual(after[1], before[1] + 120)       # wierzyciel dostał pobraną kwotę
        row = db.session.scalar(select(LoanCollection))
        self.assertEqual((row.lender_id, row.borrower_id, row.lender_budget_id, row.amount), (2, 1, 2, Decimal('120')))
        self.assertEqual(loan_collection.reserve_delta(db.session, 2, 2), Decimal('120'))
        self.assertEqual(_reserve_for_account(db.session.get(StateFinancialAccount, 2), db.session.get(StateBudget, 2)), after[1])
        self.assertEqual(loan_collection.budget_details(db.session, 1), [{'lender_id': 2, 'lender': 'Państwo 2', 'amount': Decimal('120')}])
        # Dobrowolna spłata obejmuje już tylko pozostałą część.
        db.session.execute(text('UPDATE game_state_financial_accounts SET reserve_balance=1000 WHERE panstwo_id=1')); db.session.commit()
        settle_loan(1, {'action': 'repay', 'loan_id': loan.id})
        db.session.expire_all()
        self.assertEqual(db.session.get(StateLoan, loan.id).status, 'repaid')
        self.assertEqual(db.session.scalar(select(LoanMovement.amount).where(LoanMovement.stage == 'repayment', LoanMovement.panstwo_id == 1)), Decimal('-30'))

    def test_full_collection_closes_loan_and_before_due_nothing_is_taken(self):
        loan = self.accepted('50')
        self.assertEqual(loan_collection.due_loans(db.session, 1, (2991, 2)), [])
        loan_collection.record(db.session, 1, SimpleNamespace(id=5, game_year=2992, period=1), Decimal('50'), NOW)
        db.session.commit(); db.session.expire_all()
        loan = db.session.get(StateLoan, loan.id)
        self.assertEqual((loan.status, loan.collected, loan.outstanding), ('repaid', Decimal('50'), Decimal('0')))
        self.assertEqual(loan_collection.due_amount(db.session, 1, (2992, 1)), 0)

    def test_state_shows_term_outstanding_and_forced_counts(self):
        loan = self.accepted('150')
        loan_collection.record(db.session, 1, SimpleNamespace(id=1, game_year=2992, period=1), Decimal('100'), NOW)
        db.session.commit()
        clock = patch('game.loans.period_key', side_effect=lambda moment: (2992, 1)); clock.start(); self.addCleanup(clock.stop)   # bez sektorów budżetu
        state = loan_state(db.session, 1)
        item = next(i for i in state['loans'] if i['id'] == loan.id)
        self.assertEqual((item['outstanding'], item['collected'], item['due']), ('50.00', '100.00', 'I półrocze 2992'))
        self.assertEqual(loan_state(db.session, 2)['forcedCollections'], {'1': 1})
        self.assertEqual(loan_collection.forced_counts(db.session, 2, (2993, 1)), {})   # po 4 okresach zaufanie wraca (półrocza liczone jak kwartały)
        self.assertEqual(loan_collection.forced_counts(db.session, 2, (2992, 4)), {1: 1})


class PagaTrustTests(MilitaryFixture):
    def test_each_forced_collection_lowers_trust_by_20_percent(self):
        from game.paga2.finance import loan_decision
        _, base, _ = loan_decision(100e9, 1000e9, 'neutralne', 50, 50)
        _, once, note = loan_decision(100e9, 1000e9, 'neutralne', 50, 50, forced=1)
        _, twice, _ = loan_decision(100e9, 1000e9, 'neutralne', 50, 50, forced=2)
        self.assertAlmostEqual(once, round(base * 0.8, 3))
        self.assertAlmostEqual(twice, round(base * 0.64, 3))
        self.assertIn('zaufanie ×0.80', note)
        # Kwota na granicy: bez spóźnień przyjęta, po przymusowym ściągnięciu odrzucona.
        limit = 1000e9 * base
        self.assertTrue(loan_decision(limit * 0.99, 1000e9, 'neutralne', 50, 50)[0])
        self.assertFalse(loan_decision(limit * 0.99, 1000e9, 'neutralne', 50, 50, forced=1)[0])

    def test_decision_options_read_forced_collections_from_loans_screen(self):
        from game.paga2.finance import loan_decision_options
        screen = {'reserve': str(1000e9), 'forcedCollections': {'7': 2},
                  'loans': [{'id': 1, 'borrowerId': 7, 'borrower': 'Dłużnik', 'amount': str(100e9), 'status': 'pending', 'ownRequest': False},
                            {'id': 2, 'borrowerId': 8, 'borrower': 'Rzetelny', 'amount': str(100e9), 'status': 'pending', 'ownRequest': False}]}
        ctx = SimpleNamespace(screen=lambda name: {'data': screen}, traits={}, situation={'relations': {}, 'at_war': []})
        options = {o.payload['loan_id']: o for o in loan_decision_options(ctx)}
        self.assertAlmostEqual(options[1].payload['share'], round(options[2].payload['share'] * 0.64, 3))
        self.assertIn('przymusowo ściągnięte pożyczki w ostatnich 4 okresach: 2', options[1].notes[0])


class LoanCollectionApprovalTests(ImfApprovalTests):
    """Pełne zatwierdzenie budżetu dłużnika: pożyczka po terminie pobrana przed podziałem, reszta później."""

    def test_overdue_debt_is_collected_at_budget_approval(self):   # (zastępuje scenariusz MFW tej klasy)
        create_imf_tables(); create_tables()
        loan = StateLoan(borrower_id=2, lender_id=1, requested_by=2, amount=Decimal('10000000'), status='accepted', request_id=str(uuid4()),
                         start_year=2988, start_period=1, due_year=2990, due_period=1)
        db.session.add(loan); db.session.flush()
        db.session.add(LoanMovement(loan_id=loan.id, panstwo_id=2, budget_id=None, stage='disbursement', amount=Decimal('10000000')))
        db.session.add(StateFinancialAccount(panstwo_id=2, reserve_balance=Decimal('10000000'), last_budget_id=None, last_transaction_sequence=0, created_at=NOW, updated_at=NOW))
        db.session.add(StateFinancialAccount(panstwo_id=1, reserve_balance=Decimal('0'), last_budget_id=None, last_transaction_sequence=0, created_at=NOW, updated_at=NOW))
        db.session.commit()
        self.loan_id = loan.id
        self.scenario_with_collection()

    def scenario_with_collection(self):
        from sqlalchemy import MetaData, Table, Column, Integer, String
        from game.finance_models import BudgetCategory, StateFinancialPeriod, StateTaxAssessment, StateFinancialTransaction, StateBudgetAllocation
        from game.finance_service import preview_budget, approve_manual_budget
        from game.forum_models import GameNotification
        from models import Spoleczenstwo
        from game.population_structure import PopulationStructure
        db.session.remove()
        for model in (StateBudgetAllocation, StateBudget):
            model.__table__.drop(db.engine)
        for model in (BudgetCategory, StateFinancialPeriod, StateBudget, StateBudgetAllocation, StateTaxAssessment, StateFinancialTransaction):
            metadata = MetaData()
            Table(model.__tablename__, metadata, *[Column(c.name, Integer() if c.primary_key and c.name == 'id' else String(c.type.length) if isinstance(c.type, String) else c.type,
                                                         primary_key=c.primary_key, nullable=True) for c in model.__table__.columns]).create(db.engine)
        db.session.add_all([BudgetCategory(code=code, name_pl=code, display_order=i + 1, is_reserve=code == 'reserve')
                            for i, code in enumerate(__import__('game.budget_categories', fromlist=['CODES']).CODES)])
        db.session.execute(text('UPDATE panstwa SET panstwo_populacja=1000,panstwo_PKB=5000000 WHERE PANSTWO_ID=2'))
        db.session.execute(text('UPDATE regiony SET region_stan_infra_drogowej=50,region_stan_infra_kolejowej=50,region_stan_infra_energetycznej=50,region_stan_infra_mieszkalnej=50,region_polozenie_id=1 WHERE region_id=2'))
        db.session.add(PopulationStructure(panstwo_id=2, children=20, working=60, seniors=20, version=1, actor='Test'))
        db.session.add(Spoleczenstwo(panstwo_id=2, zadowolenie_spoleczne=60, stabilnosc_spoleczna=70, poziom_edukacji=80, zdrowie_publiczne=75, przestepczosc=8, zaufanie_do_wladzy=61))
        db.session.commit()
        with patch('game.finance_service.game_now', return_value=NOW), patch('game.imf.game_now', return_value=NOW):
            quote = preview_budget(2, pit_rate=10, cit_rate=0, shares={'reserve': 100})
            available = Decimal('10000000') + Decimal(quote['tax_total'])
            expected = min(Decimal('10000000'), (available * Decimal('0.65')).quantize(Decimal('0.01'), rounding='ROUND_DOWN'))
            self.assertEqual((quote['imf_collection'], quote['loan_collection']), (0, expected))
            self.assertEqual(quote['budget_total'], available - expected)
            self.assertEqual(quote['loan_collections'], [{'lender_id': 1, 'lender': 'Państwo 1', 'amount': expected}])
            approve_manual_budget(2, year=2990, period=1, expected_basis=quote['basis_token'], pit_rate=10, cit_rate=0, shares={'reserve': 100})
        db.session.expire_all()
        budget = db.session.scalar(select(StateBudget).where(StateBudget.panstwo_id == 2))
        self.assertEqual(Decimal(budget.loan_collection), expected)
        self.assertEqual(Decimal(budget.budget_total), Decimal(budget.opening_reserve) + Decimal(budget.tax_total) - Decimal(budget.loan_collection))
        account = db.session.get(StateFinancialAccount, 2)
        self.assertEqual(account.reserve_balance, Decimal(budget.closing_reserve))
        self.assertEqual(_reserve_for_account(account, budget), account.reserve_balance)
        loan = db.session.get(StateLoan, self.loan_id)
        self.assertEqual((loan.collected, loan.status), (expected, 'accepted' if expected < Decimal('10000000') else 'repaid'))
        self.assertEqual(db.session.get(StateFinancialAccount, 1).reserve_balance, expected)   # rezerwa wierzyciela (przed jego 1. budżetem)
        self.assertEqual(_reserve_for_account(db.session.get(StateFinancialAccount, 1), None), expected)
        operations = list(db.session.scalars(select(StateFinancialTransaction.operation_type)))
        self.assertEqual(operations.count('LOAN_COLLECTION'), 1)
        self.assertEqual(loan_collection.budget_details(db.session, budget.id), [{'lender_id': 1, 'lender': 'Państwo 1', 'amount': expected}])
        texts = list(db.session.scalars(select(GameNotification.system_text)))
        self.assertTrue(any('minął termin spłaty' in (t or '') for t in texts))
