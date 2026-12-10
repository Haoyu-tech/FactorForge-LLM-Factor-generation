"""Render explanation and saved risk diagnostics for the README example.

python render_factor_diagnostics.py INPUT_JSON, with the same input as
render_factor_example.py. Panels 01 and 02 describe the example's formula and
are written by hand; every number is read from the saved evaluation.
"""
import json
import sys
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

d=json.loads(Path(sys.argv[1]).read_text())
r=d['result']
m=r['metrics']
freq=d.get('frequency') or next(f for f in ('month','week','day') if f in r['decileCurves'])
cadence={'day':'Daily','week':'Weekly','month':'Monthly'}[freq]
ff5=lambda key: m[f'{freq}.asset_pricing.ff5.{key}']
plt.rcParams.update({'font.family':'DejaVu Sans','font.size':11,'text.color':'#132f38',
 'axes.spines.top':False,'axes.spines.right':False,'axes.edgecolor':'#d3e1df',
 'xtick.color':'#536d77','ytick.color':'#536d77'})
fig=plt.figure(figsize=(16,11),facecolor='#f3f8f6')
fig.text(.05,.95,'FactorForge | Signal interpretation',fontsize=24,weight='bold')
fig.text(.05,.91,f"Saved US equity example  /  {d['split'].title()} set: {r['startDate'][:4]}–{r['endDate'][:4]}  /  {cadence} rebalancing",color='#536d77')
sections=[
 ('01  WHAT THE FORMULA MEASURES',
  'Product of three cross-sectional ranks, smoothed by a 20-day linearly decaying average: where current\n'
  'operating profitability sits within its own 504-day history (averaged over 60 days), 12-1 month price\n'
  'momentum, and a penalty of up to 30% on names with the largest daily return of the last 20 days.'),
 ('02  ECONOMIC INTERPRETATION',
  'Favors firms whose profitability is improving against their own history and whose prices already\n'
  'trend up, while avoiding recent lottery-like spikes. Agreement between a fundamental and a price\n'
  'signal is a hypothesis about persistence, not evidence of causality.'),
 ('03  HOW TO READ THE RESULTS',
  f"RankIC is {m['Rank IC']:.4f} (RankICIR {m['Rank ICIR']:.3f}). Decile monotonicity is {m[f'{freq}.decile_monotonicity']:.3f}; the long-short\n"
  f"net return is {m[f'{freq}.long_short.annualized_net_return']:.2%} per year with a Sharpe of {m[f'{freq}.long_short.sharpe_ratio']:.2f}. Long-only returns also include\n"
  'market exposure and should not be interpreted as pure factor alpha.'),
]
for i,(title,body) in enumerate(sections):
 y=.70-i*.17
 fig.add_artist(FancyBboxPatch((.05,y),.90,.135,boxstyle='round,pad=0.012',
   transform=fig.transFigure,facecolor='white',edgecolor='#dce7e4',zorder=0))
 fig.text(.067,y+.099,title,color='#0f766e',fontsize=11,weight='bold')
 fig.text(.067,y+.021,body,fontsize=11,linespacing=1.6)

ax=fig.add_axes([.085,.12,.40,.16],facecolor='white')
keys=['mktrf','smb','hml','rmw','cma']
betas=[ff5(f'beta_{k}') for k in keys]
ax.barh(['Market','Size (SMB)','Value (HML)','Profitability (RMW)','Investment (CMA)'],betas,color=['#0f766e' if b>=0 else '#b66c57' for b in betas])
ax.axvline(0,color='#9cadaa',lw=1)
ax.set_title('FF5 regression loadings',loc='left',fontsize=12,weight='bold',pad=12)
ax.set_xlabel('Regression coefficient (long-short portfolio, daily returns)',fontsize=9)
ax.tick_params(axis='y',labelsize=9)
ax.grid(axis='x',alpha=.15)
p=ff5('alpha_p_value')
fig.text(.57,.29,'ALPHA & INTERPRETATION CHECK',color='#0f766e',weight='bold')
fig.text(.57,.25,f"FF5 annualized alpha: {ff5('alpha_annualized'):.2%}",fontsize=13)
fig.text(.57,.215,f"t-statistic: {ff5('alpha_t_stat'):.2f}   |   p-value: {p:.3f}")
fig.text(.57,.185,f"R²: {ff5('r_squared'):.2f}   |   {ff5('observations'):,.0f} daily returns, Newey-West ({ff5('hac_lags'):.0f} lags)",fontsize=10,color='#536d77')
fig.text(.57,.155,f"{'Significant' if p<.05 else 'Not significant'} at the conventional 5% level.",fontsize=10,color='#0f766e' if p<.05 else '#936346')
fig.text(.57,.095,'Audit note: the saved name matches the expression: 504-day\nprofitability percentile (P60), 21–252-day momentum,\n20-day lottery penalty and 20-day decay.',fontsize=10,linespacing=1.5)
fig.text(.05,.035,'Saved research diagnostics; not live trading performance. Verify point-in-time fundamentals and return assumptions before use.',fontsize=9,color='#536d77')
out=Path(__file__).parent/'assets'/'factor-interpretation-example.png'
fig.savefig(out,dpi=180,facecolor=fig.get_facecolor())
print(out)
