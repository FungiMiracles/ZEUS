"""PAGA2 — rozbudowa infrastruktury regionów do progów efektów (29 Nov 2026).

Progi z game.infrastructure_effects (10 / 30 / 60 / 80; 80 = pełny efekt):
- infrastruktura energetyczna → moc elektrowni w regionie (25% / 50% / 80% / 100% mocy nominalnej) — regiony z elektrowniami,
- infrastruktura kolejowa → czas wydobycia kopalń w regionie (poniżej 10 brak wydobycia; ×1,6 / ×1,4 / ×1,2 / ×1,0) — regiony z kopalniami,
- infrastruktura portowa → limit ładunku oferty eksportowej (100 / 300 / 500 / bez limitu; poniżej 10 wyłącznie węgiel) — region
  głównego własnego portu (miasto portowe; najwyższy poziom portu).
PAGA2 rozbudowuje infrastrukturę do najbliższego progu, który podnosi efekt, w ramach rozwagi finansowej (limit jednej akcji sektora
infrastruktury; przy mniejszym budżecie — mniej poziomów, kolejne w następnych przebiegach). Najwyżej jedna rozbudowa na przebieg
(grupa „infra:region”). Rozbudowa przez ekran infrastruktury gracza (/game/infrastruktura/rozbuduj), bez sięgania po rezerwę.
"""
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from extensions import db
from game.industry_catalog import POWER_PLANTS
from game.paga2.engine import Adapter,register
from game.paga2.scoring import Option
from game.paga2.finance import result

PATH='/game/infrastruktura/rozbuduj'
THRESHOLDS=(10,30,60,80)
METRICS={'energy':'energetycznej','rail':'kolejowej','port':'portowej'}


def next_threshold(value):
    """Najbliższy próg efektu powyżej bieżącego poziomu (None: pełny efekt osiągnięty)."""
    return next((t for t in THRESHOLDS if value<t),None)


def regions(ctx,h):
    """Własne, nieokupowane regiony z poziomami infrastruktury, ludnością (koszt rozbudowy) i trwającymi rozbudowami."""
    from models import Region,Miasto
    from game.infrastructure_models import InfrastructureProject as Project
    from game.infrastructure_service import region_population
    own=[r['id'] for r in h.regions]
    if not own:return {},set(),{}
    with Session(db.engine) as session:
        rows={}
        for region in session.scalars(select(Region).where(Region.region_id.in_(own))):
            rows[region.region_id]={'name':region.region_nazwa,'energy':region.region_stan_infra_energetycznej,'rail':region.region_stan_infra_kolejowej,
                                    'port':region.region_stan_infra_portowej,'coastal':region.region_polozenie_id not in (None,1),
                                    'population':int(region_population(session,region) or 0)}
        busy={(r,m) for r,m in session.execute(select(Project.region_id,Project.metric).where(Project.region_id.in_(own),Project.completed_at.is_(None)))}
        ports=dict(session.execute(select(Miasto.region_id,func.count(Miasto.miasto_id)).where(Miasto.region_id.in_(own),Miasto.czy_portowe=='TAK').group_by(Miasto.region_id)).all())
    return rows,busy,ports


def targets(h,rows,ports):
    """[(region, metryka, powód, podstawa oceny, efekty)] — gdzie podniesienie infrastruktury do progu zmienia efekt w grze."""
    out=[]
    deficit=h.energy_surplus()<0
    plants={}
    for p in h.plants:
        if p['kind'] in POWER_PLANTS and p['health']>=3 and p.get('ready',True):
            plants[p['region']]=plants.get(p['region'],0)+POWER_PLANTS[p['kind']]['production'][p.get('level',1)-1]
    for region,nominal in plants.items():
        out.append((region,'energy',f'elektrownie w regionie: {nominal:.0f} jedn. mocy nominalnej',3.0+(4.0 if deficit else 0),{'infrastructure':1.0,'production':.6}))
    mines={m['region'] for m in h.mines}
    for region in mines:
        level=rows.get(region,{}).get('rail')
        out.append((region,'rail','kopalnie w regionie (czas wydobycia)',3.0+(5.0 if level is not None and level<10 else 0),{'infrastructure':1.0,'production':.8}))
    port_regions=[r for r in ports if rows.get(r,{}).get('coastal')]
    if port_regions:
        main=max(port_regions,key=lambda r:(rows[r]['port'] or 0,-r))
        out.append((main,'port','główny port (limit ładunku eksportu)',2.0,{'infrastructure':.8,'trade':1.0}))
    return out


def propose(ctx):
    from game.paga2.planner import _holdings
    from game.infrastructure_service import quote
    h=_holdings(ctx)
    rows,busy,ports=regions(ctx,h)
    budget=ctx.sector_start('infrastructure')
    options=[]
    for region,metric,why,base,effects in targets(h,rows,ports):
        row=rows.get(region)
        if row is None or (region,metric) in busy:continue
        value=row[metric]
        if value is None or not 0<=value<100:continue
        target=next_threshold(value)
        if target is None or row['population']<=0:continue
        unit,days=quote(row['population'],metric)
        unit=float(unit)
        affordable=int(ctx.limits['per_action']*budget//unit) if unit>0 else 0
        levels=min(target-value,affordable)
        if levels<1:continue
        reached=value+levels
        note=f'Poziom {value} → {reached} (próg efektu {target}); {why}.'
        if reached<target:note+=f' Rozbudowa częściowa — reszta w kolejnych przebiegach (limit jednej akcji).'
        options.append(Option(key=f'infra:{metric}:{region}',domain='economy',action='INFRA_'+metric.upper(),
                              label=f'Rozbudowa infrastruktury {METRICS[metric]}: {row["name"]} ({value} → {reached})',
                              cost=unit*levels,sector='infrastructure',effects=effects,traits={'industrialism':.4,'ambition':.2},base=base,
                              notes=[note,f'Koszt {unit*levels/1e9:.1f} MLD ROI, czas {days*levels} dni gry.'],
                              payload={'region_id':region,'metric':metric,'levels':levels,'use_reserve':False,'group':'infra:region'}))
    return options


def execute(ctx,option):
    p=option.payload
    status,data=ctx.call(PATH,json={'region_id':p['region_id'],'metric':p['metric'],'levels':p['levels'],'use_reserve':False})
    return result(status,data if isinstance(data,dict) else {})


ADAPTER=register(Adapter(name='region_infra',modes=('CYCLIC',),propose=propose,execute=execute))
