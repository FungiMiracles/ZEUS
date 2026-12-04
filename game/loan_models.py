"""Wnioski o pożyczkę i dwustronna historia ruchów rezerwy."""
from extensions import db
from game.models import utc_now


class StateLoan(db.Model):
    __tablename__='game_state_loans'
    id=db.Column(db.Integer,primary_key=True)
    borrower_id=db.Column(db.Integer,db.ForeignKey('panstwa.PANSTWO_ID'),nullable=False,index=True)
    lender_id=db.Column(db.Integer,db.ForeignKey('panstwa.PANSTWO_ID'),nullable=False,index=True)
    requested_by=db.Column(db.Integer,db.ForeignKey('game_users.id'),nullable=False)
    amount=db.Column(db.Numeric(30,2),nullable=False)
    status=db.Column(db.String(16),nullable=False,default='pending')
    request_id=db.Column(db.String(36),nullable=False)
    created_at=db.Column(db.DateTime,nullable=False,default=utc_now)
    resolved_at=db.Column(db.DateTime)
    # 4 Dec 2026: termin spłaty — 4 okresy budżetowe od okresu wypłaty (pożyczki sprzed zmiany: od okresu wdrożenia);
    # po terminie niespłacona część jest pobierana z budżetu dłużnika przed podziałem środków (game.loan_collection).
    start_year=db.Column(db.Integer)
    start_period=db.Column(db.SmallInteger)
    due_year=db.Column(db.Integer)
    due_period=db.Column(db.SmallInteger)
    collected=db.Column(db.Numeric(30,2),nullable=False,default=0,server_default='0')   # suma przymusowo pobranych części
    __table_args__=(db.UniqueConstraint('borrower_id','request_id',name='uq_state_loan_request'),db.CheckConstraint("amount>0 AND borrower_id<>lender_id AND status IN ('pending','accepted','rejected','cancelled','repaid')",name='ck_state_loan_values'),
                    db.CheckConstraint('collected>=0 AND collected<=amount',name='ck_state_loan_collected'),{'mysql_engine':'InnoDB'})

    @property
    def outstanding(self):
        """Pozostało do spłaty (kwota pożyczki minus przymusowo pobrane części)."""
        return self.amount-(self.collected or 0)


class LoanMovement(db.Model):
    __tablename__='game_loan_movements'
    id=db.Column(db.Integer,primary_key=True)
    loan_id=db.Column(db.Integer,db.ForeignKey('game_state_loans.id'),nullable=False)
    panstwo_id=db.Column(db.Integer,db.ForeignKey('panstwa.PANSTWO_ID'),nullable=False,index=True)
    budget_id=db.Column(db.BigInteger,db.ForeignKey('game_state_budgets.id'),index=True)
    stage=db.Column(db.String(16),nullable=False)
    amount=db.Column(db.Numeric(30,2),nullable=False)
    created_at=db.Column(db.DateTime,nullable=False,default=utc_now)
    __table_args__=(db.UniqueConstraint('loan_id','panstwo_id','stage',name='uq_loan_movement'),db.CheckConstraint("amount<>0 AND stage IN ('disbursement','repayment')",name='ck_loan_movement'),{'mysql_engine':'InnoDB'})


class LoanCollection(db.Model):
    """4 Dec 2026: przymusowe pobranie (części) pożyczki z budżetu dłużnika po terminie spłaty.

    Po stronie dłużnika kwota jest częścią budżetu (game_state_budgets.loan_collection, transakcja LOAN_COLLECTION), więc nie
    wchodzi do niezgodności rezerwy. Po stronie wierzyciela zasila rezerwę poza budżetem — lender_budget_id wskazuje jego
    budżet bieżący w chwili pobrania (None: przed pierwszym budżetem), a game.loan_collection.reserve_delta dolicza ją
    do rozliczenia rezerwy (finance_service._reserve_for_account)."""
    __tablename__='game_loan_collections'
    id=db.Column(db.Integer,primary_key=True)
    loan_id=db.Column(db.Integer,nullable=False,index=True)
    borrower_id=db.Column(db.Integer,nullable=False,index=True)
    lender_id=db.Column(db.Integer,nullable=False,index=True)
    budget_id=db.Column(db.BigInteger,nullable=False,index=True)       # budżet dłużnika, z którego pobrano
    lender_budget_id=db.Column(db.BigInteger,index=True)
    amount=db.Column(db.Numeric(30,2),nullable=False)
    game_year=db.Column(db.Integer,nullable=False)
    period=db.Column(db.SmallInteger,nullable=False)
    game_at=db.Column(db.DateTime,nullable=False)
    created_at=db.Column(db.DateTime,nullable=False,default=utc_now)
    __table_args__=(db.UniqueConstraint('loan_id','budget_id',name='uq_loan_collection_budget'),db.CheckConstraint('amount>0',name='ck_loan_collection_amount'),
                    {'mysql_engine':'InnoDB'})
