import numpy as np
import pandas as pd
import operator
from joblib import Parallel, delayed


def datatype_adapter(func):
    def wrapper(*args):
        if len(args) == 1 and isinstance(args[0], np.ndarray):
            new_args = (pd.DataFrame(args[0]),)
            result = func(*new_args)
            return result
        if len(args) == 1 and isinstance(args[0], (float, int)):
            new_args = (pd.DataFrame([args[0]]),)
            result = func(*new_args)
            return float(result.iloc[0])
        if (len(args) == 2 and isinstance(args[0], np.ndarray) and not isinstance(args[1], np.ndarray)):
            new_args = (pd.DataFrame(args[0]), args[1])
            result = func(*new_args)
        elif (len(args) == 2 and isinstance(args[1], np.ndarray) and not isinstance(args[0], np.ndarray)):
            new_args = (args[0], pd.DataFrame(args[1]))
            result = func(*new_args)
        else:
            result = func(*args)
        return result

    return wrapper

@datatype_adapter
def DELTA(df:pd.DataFrame, p:int=1):
    assert p >= 0, ValueError("DELTA period must be >= 0 (look-ahead bias)")
    return df.groupby('instrument').transform(lambda x: x.diff(periods=p))

@datatype_adapter
def RANK(df:pd.DataFrame):
    """Cross-sectional rank."""
    return df.groupby('datetime').rank(pct=True)

@datatype_adapter
def MEAN(df:pd.DataFrame):
    """Cross-sectional mean, broadcast back to every stock row."""
    return df.groupby('datetime').transform('mean')

@datatype_adapter
def STD(df:pd.DataFrame):
    """Cross-sectional standard deviation, broadcast back to every stock row."""
    return df.groupby('datetime').transform('std')

@datatype_adapter
def SKEW(df:pd.DataFrame):
    """Cross-sectional skewness."""
    from scipy.stats import skew as scipy_skew
    return df.groupby('datetime').transform(lambda x: scipy_skew(x.dropna(), nan_policy='omit') if len(x.dropna()) >= 3 else np.nan)

@datatype_adapter
def KURT(df:pd.DataFrame):
    """Cross-sectional kurtosis."""
    from scipy.stats import kurtosis
    def calc_kurt(group):
        k = kurtosis(group.dropna(), fisher=True, nan_policy='omit')
        return pd.Series(k, index=group.index)
    return df.groupby('datetime').transform(lambda x: kurtosis(x.dropna(), fisher=True, nan_policy='omit') if len(x.dropna()) >= 4 else np.nan)

@datatype_adapter
def MEDIAN(df:pd.DataFrame):
    """Cross-sectional median, broadcast back to every stock row."""
    return df.groupby('datetime').transform('median')


@datatype_adapter
def TS_KURT(df:pd.DataFrame, p:int=5):
    """Rolling kurtosis."""
    from scipy.stats import kurtosis
    def rolling_kurt(x):
        return x.rolling(p, min_periods=min(4, p)).apply(
            lambda arr: kurtosis(arr, fisher=True, nan_policy='omit') if len(arr.dropna()) >= 4 else np.nan,
            raw=False
        )
    return df.groupby('instrument').transform(rolling_kurt)

@datatype_adapter
def TS_SKEW(df:pd.DataFrame, p:int=5):
    """Rolling skewness."""
    from scipy.stats import skew as scipy_skew
    def rolling_skew(x):
        return x.rolling(p, min_periods=min(3, p)).apply(
            lambda arr: scipy_skew(arr, nan_policy='omit') if len(arr.dropna()) >= 3 else np.nan,
            raw=False
        )
    return df.groupby('instrument').transform(rolling_skew)

@datatype_adapter
def TS_RANK(df:pd.DataFrame, p:int=5):
    """Time-series percentile rank."""
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).rank(pct=True))

@datatype_adapter
def TS_MAX(df:pd.DataFrame, p:int=5):
    """Time-series max."""
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).max())

@datatype_adapter
def TS_MIN(df:pd.DataFrame, p:int=5):
    """Time-series min."""
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).min())

@datatype_adapter
def TS_MEAN(df:pd.DataFrame, p:int=5):
    """Time-series mean."""
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).mean())

@datatype_adapter
def TS_MEDIAN(df:pd.DataFrame, p:int=5):
    """Time-series median."""
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).median())

@datatype_adapter
def PERCENTILE(df: pd.DataFrame, q: float, p: int = None):
    """
    Quantile of given data. q in [0,1]; if p given, rolling quantile.
    """
    assert 0 <= q <= 1, "Quantile q must be in [0, 1]"
    
    if p is not None:
        return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).quantile(q))
    else:
        # Expanding, not full-sample: a whole-history quantile reads future data.
        return df.groupby('instrument').transform(lambda x: x.expanding(min_periods=1).quantile(q))



@datatype_adapter
def TS_SUM(df:pd.DataFrame, p:int=5):
    """Time-series rolling sum."""
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).sum())


@datatype_adapter
def TS_ARGMAX(df: pd.DataFrame, p: int = 5):
    """Days since max in past p days."""
    def rolling_argmax(window):
        return len(window) - window.argmax() - 1
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).apply(rolling_argmax, raw=True))

@datatype_adapter
def TS_ARGMIN(df: pd.DataFrame, p: int = 5):
    """Days since min in past p days."""
    def rolling_argmin(window):
        return len(window) - window.argmin() - 1
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).apply(rolling_argmin, raw=True))



def MAX(x, y=None, z=None):
    """MAX(A): cross-sectional max of A on each day, given to every stock.
    MAX(A, B[, C]): element-wise max; B and C may be numbers.

    One function for both forms: two definitions under one name left only
    the second, so the documented MAX(A) raised a TypeError.
    """
    if y is None:
        return x.groupby('datetime').transform('max')
    if z is None:
        return np.maximum(x, y)
    return np.maximum(np.maximum(x, y), z)


def MIN(x, y=None, z=None):
    """MIN(A): cross-sectional min of A on each day, given to every stock.
    MIN(A, B[, C]): element-wise min; B and C may be numbers.
    """
    if y is None:
        return x.groupby('datetime').transform('min')
    if z is None:
        return np.minimum(x, y)
    return np.minimum(np.minimum(x, y), z)



@datatype_adapter
def ABS(df:pd.DataFrame):
    """Element-wise absolute value."""   
    return df.groupby('instrument').transform(lambda x: x.abs())    

@datatype_adapter
def DELAY(df:pd.DataFrame, p:int=1):
    """Delay data by p periods."""
    assert p >= 0, ValueError("DELAY period must be >= 0 (look-ahead bias)")
    return df.groupby('instrument').transform(lambda x: x.shift(p))


def TS_CORR(df1:pd.Series, df2: np.ndarray | pd.Series, p:int=5):
    """Rolling correlation of two series."""
    if isinstance(df2, np.ndarray):
        if p != len(df2):
            p = len(df2)
        def corr(window):
            x = window
            y = df2[:len(window)]
            mean_x = np.mean(x)
            mean_y = np.mean(y)
            
            cov = np.sum((x - mean_x) * (y - mean_y))
            std_x = np.sqrt(np.sum((x - mean_x) ** 2))
            std_y = np.sqrt(np.sum((y - mean_y) ** 2))
            
            if std_x == 0 or std_y == 0:
                return 0.0
            return cov / (std_x * std_y)
        
        return df1.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=2).apply(corr, raw=True))
    elif isinstance(df2, (pd.Series, pd.DataFrame)):
        def rolling_corr(group, df2, p):
            instrument = group.name
            if isinstance(df2, pd.DataFrame) and 'instrument' in df2.index.names:
                df2_group = df2.xs(instrument, level='instrument')
            elif isinstance(df2, pd.Series) and 'instrument' in df2.index.names:
                df2_group = df2.xs(instrument, level='instrument')
            else:
                df2_group = df2
            return group.rolling(p, min_periods=2).corr(df2_group)

        result = df1.groupby('instrument').apply(lambda x: rolling_corr(x, df2, p))
        result = result.reset_index(level=0, drop=True).sort_index()
        return result
    else:
        raise TypeError(f"TS_CORR does not support df2 type: {type(df2)}")


def TS_COVARIANCE(df1:pd.DataFrame, df2:pd.DataFrame, p:int=5):  
    """Rolling covariance of two series."""
    if isinstance(df2, np.ndarray):
        if p != len(df2):
            p = len(df2)
        def cov(window):
            return np.cov(window, df2[:len(window)])[0, 1] if len(window) > 1 else 0.0
        return df1.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=2).apply(cov, raw=True))
    elif isinstance(df2, (pd.Series, pd.DataFrame)):
        def rolling_cov(group, df2, p):
            instrument = group.name
            if isinstance(df2, pd.DataFrame) and 'instrument' in df2.index.names:
                df2_group = df2.xs(instrument, level='instrument')
            elif isinstance(df2, pd.Series) and 'instrument' in df2.index.names:
                df2_group = df2.xs(instrument, level='instrument')
            else:
                df2_group = df2
            return group.rolling(p, min_periods=2).cov(df2_group)

        result = df1.groupby('instrument').apply(lambda x: rolling_cov(x, df2, p))
        result = result.reset_index(level=0, drop=True).sort_index()
        return result
    else:
        raise TypeError(f"TS_COVARIANCE does not support df2 type: {type(df2)}")

@datatype_adapter
def TS_STD(df:pd.DataFrame, p:int=20):
    """Rolling standard deviation."""
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).std())





@datatype_adapter
def TS_VAR(df: pd.DataFrame, p: int = 5, ddof: int = 1):
    """Rolling variance."""
    return df.groupby('instrument').transform(
        lambda x: x.rolling(p, min_periods=1).var(ddof=ddof)
    )

@datatype_adapter
def SIGN(df: pd.DataFrame):
    """Element-wise sign."""
    return np.sign(df)

@datatype_adapter
def SMA(df:pd.DataFrame, m:float=None, n:float=None):
    """Simple moving average. Y_{i+1} = m/n*X_i + (1 - m/n)*Y_i if n given."""
        
    if isinstance(m, int) and m >= 1 and n is None:
        return df.groupby('instrument').transform(lambda x: x.rolling(m, min_periods=1).mean())
    else:
        return df.groupby('instrument').transform(lambda x: x.ewm(alpha=n/m).mean())

@datatype_adapter
def EMA(df:pd.DataFrame, p):
    """Exponential moving average with period p."""
    return df.groupby('instrument').transform(lambda x: x.ewm(span=int(p), min_periods=1).mean())
    
@datatype_adapter
def WMA(df:pd.DataFrame, p:int=20):
    """
    Weighted moving average over p periods (recent has higher weight).
    """
    weights = [0.9**i for i in range(p)][::-1]
    def calculate_wma(window):
        return (window * weights[:len(window)]).sum() / sum(weights[:len(window)])

    return df.groupby('instrument').transform(lambda x: x.rolling(window=p, min_periods=1).apply(calculate_wma, raw=True))

@datatype_adapter
def COUNT(cond:pd.DataFrame, p:int=20):
    """
    Conditional count over rolling window p.
    """
    return cond.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).sum())

@datatype_adapter
def SUMIF(df:pd.DataFrame, p:int, cond:pd.DataFrame):
    """
    Rolling sum of df where cond is true over window p.
    """
    return (df * cond).groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).sum())

@datatype_adapter
def FILTER(df:pd.DataFrame, cond:pd.DataFrame):
    """
    Filter series by condition; where cond is false, set to 0.
    """
    return df.mul(cond)
    

@datatype_adapter
def PROD(df:pd.DataFrame, p:int=5):
    """
    Rolling product over window p.
    """

    if isinstance(p, int):
        return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).apply(lambda x: x.prod(), raw=True))
    else:
        return df.mul(p)    

@datatype_adapter
def DECAYLINEAR(df:pd.DataFrame, p:int=5):
    """
    Linearly decay weighted average over p periods.
    """
    assert isinstance(p, int), ValueError(f"DECAYLINEAR expects positive int, got {type(p).__name__}")
    decay_weights = np.arange(1, p+1, 1)
    decay_weights = decay_weights / decay_weights.sum()
    
    def calculate_deycaylinear(window):
        return (window * decay_weights[:len(window)]).sum()
    
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).apply(calculate_deycaylinear, raw=True))

@datatype_adapter
def HIGHDAY(df:pd.DataFrame, p:int=5):
    """
    Days since max in window p.
    """
    assert isinstance(p, int), ValueError(f"HIGHDAY expects positive int, got {type(p).__name__}")
    def highday(window):
        return len(window) - window.argmax(axis=0)
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).apply(highday, raw=True))

@datatype_adapter
def LOWDAY(df:pd.DataFrame, p:int=5):
    """
    Days since min in window p.
    """
    assert isinstance(p, int), ValueError(f"LOWDAY expects positive int, got {type(p).__name__}")
    def lowday(window):
        return len(window) - window.argmin(axis=0)
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).apply(lowday, raw=True))
    

def SEQUENCE(n):
    """
    Sequence 1 to n.
    """
    assert isinstance(n, int), ValueError(f"SEQUENCE(n) expects positive int, got {type(n).__name__}")
    return np.linspace(1, n, n, dtype=np.float32)

@datatype_adapter
def SUMAC(df:pd.DataFrame, p:int=10):
    """
    Rolling cumulative sum over window p.
    """
    assert isinstance(p, int), ValueError(f"SUMAC expects positive int, got {type(p).__name__}")
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).sum())



def _as_series(obj):
    """Single-column DataFrame -> Series; Series unchanged; else None."""
    if isinstance(obj, pd.Series):
        return obj
    if isinstance(obj, pd.DataFrame) and obj.shape[1] == 1:
        return obj.iloc[:, 0]
    return None


def _fast_rolling_ols(df1, df2, p: int):
    """Vectorized per-instrument rolling OLS of df1 (y) on df2 (x) with intercept.

    Returns (beta, residual_at_window_end) as Series on df1's index, or None when
    the inputs are not two aligned (datetime, instrument) series, in which case
    callers fall back to the original row-by-row lstsq loop.

    Matches the loop: inputs are zero-filled, the first p-1 rows of each
    instrument are NaN, and every window holds exactly p rows. For a window
    whose x is (numerically) constant, lstsq returns the minimum-norm solution
    of [x, 1] @ [b, a] = y, i.e. b = c * mean(y) / (c**2 + 1) and residual
    y_t - mean(y); the same is reproduced here.
    """
    y, x = _as_series(df1), _as_series(df2)
    if y is None or x is None or not isinstance(p, (int, np.integer)) or p < 2:
        return None
    if not isinstance(y.index, pd.MultiIndex) or 'instrument' not in y.index.names:
        return None
    if not y.index.equals(x.index):
        return None

    yv = pd.to_numeric(y, errors='coerce').fillna(0).to_numpy(dtype=np.float64)
    xv = pd.to_numeric(x, errors='coerce').fillna(0).to_numpy(dtype=np.float64)
    codes, _ = pd.factorize(y.index.get_level_values('instrument'), sort=True)
    # groupby('instrument') keeps original row order inside each group.
    order = np.argsort(codes, kind='stable')
    c, ys, xs = codes[order], pd.Series(yv[order]), pd.Series(xv[order])

    n = len(c)
    starts = np.r_[0, np.flatnonzero(np.diff(c)) + 1]
    lengths = np.diff(np.r_[starts, n])
    pos_in_group = np.arange(n) - np.repeat(starts, lengths)
    full_window = pos_in_group >= p - 1  # window lies inside one instrument

    rx, ry = xs.rolling(p), ys.rolling(p)
    mean_x = rx.mean().to_numpy()
    mean_y = ry.mean().to_numpy()
    var_x = rx.var(ddof=0).to_numpy()
    cov_xy = rx.cov(ys, ddof=0).to_numpy()

    degenerate = var_x <= 1e-10 * (var_x + mean_x ** 2)
    with np.errstate(divide='ignore', invalid='ignore'):
        beta = np.where(degenerate, mean_x * mean_y / (mean_x ** 2 + 1.0), cov_xy / var_x)
    resid = np.where(degenerate, ys.to_numpy() - mean_y,
                     (ys.to_numpy() - mean_y) - beta * (xs.to_numpy() - mean_x))
    beta[~full_window] = np.nan
    resid[~full_window] = np.nan

    out_beta = np.empty(n); out_resid = np.empty(n)
    out_beta[order] = beta
    out_resid[order] = resid
    beta_s = pd.Series(out_beta, index=y.index).sort_index()
    resid_s = pd.Series(out_resid, index=y.index).sort_index()
    return beta_s, resid_s


def calculate_beta(y, x):
    """Regression coefficient (beta)."""
    X = np.vstack([x, np.ones(len(x))]).T
    beta, _ = np.linalg.lstsq(X, y, rcond=None)[0]
    return beta

def rolling_beta(df1_group, df2_group, p):
    """Rolling beta of df1 on df2."""
    result = np.empty(len(df1_group))
    result[:] = np.nan

    for i in range(p - 1, len(df1_group)):
        window_y = df1_group.iloc[i - p + 1 : i + 1].values
        window_x = df2_group.iloc[:p].values if df1_group.shape != df2_group.shape else df2_group.iloc[i - p + 1 : i + 1].values
        result[i] = calculate_beta(window_y, window_x)

    return pd.Series(result, index=df1_group.index)


def REGBETA(df1: pd.DataFrame, df2: pd.DataFrame, p: int = 5, n_jobs: int = -1):
    """
    Rolling regression coefficient (beta) of df1 on df2.
    """
    assert not (isinstance(df2, np.ndarray) and isinstance(df1, np.ndarray)), "df1 and df2 cannot both be np.ndarray; at least one must be DataFrame (e.g. $close)."
    if isinstance(df2, np.ndarray) or isinstance(df1, np.ndarray):
        if isinstance(df1, np.ndarray):
            df3 = df1
            df1 = df2
            df2 = df3
            p = min(len(df2), p)
            df2 = pd.Series(df2)
        df1 = df1.fillna(0)
        
        df1_groups = list(df1.groupby('instrument'))
        df2 = pd.Series(df2[:p])
        
        results = Parallel(n_jobs=n_jobs)(
            delayed(rolling_beta)(df1_group, df2, p)
            for _, df1_group in df1_groups
        )
        
        result = pd.concat(results)
        result = result.sort_index()
        return result
    
    else:
        assert df1.index.equals(df2.index), "df1 and df2 indices must align"

        fast = _fast_rolling_ols(df1, df2, p)
        if fast is not None:
            return fast[0]

        df1 = df1.fillna(0)
        df2 = df2.fillna(0)

        df1_groups = list(df1.groupby('instrument'))
        df2_groups = list(df2.groupby('instrument'))
        
        if len(df1_groups) != len(df2_groups):
            raise ValueError("df1 and df2 group counts must match.")
        
        results = Parallel(n_jobs=n_jobs)(
            delayed(rolling_beta)(df1_group, df2_group, p)
            for (_, df1_group), (_, df2_group) in zip(df1_groups, df2_groups)
        )
        
        result = pd.concat(results)
        result = result.sort_index()
        return result



def calculate_residuals(y, x):
    """Residual (actual - predicted)."""
    X = np.vstack([x, np.ones(len(x))]).T
    beta, intercept = np.linalg.lstsq(X, y, rcond=None)[0]
    y_pred = beta * x + intercept
    residuals = y - y_pred
    return residuals[-1]

def rolling_residuals(df1_group, df2_group, p):
    """Rolling residual of df1 on df2."""
    result = np.empty(len(df1_group))
    result[:] = np.nan

    for i in range(p - 1, len(df1_group)):
        window_y = df1_group.iloc[i - p + 1 : i + 1].values
        window_x = df2_group.iloc[:p].values if df1_group.shape != df2_group.shape else df2_group.iloc[i - p + 1 : i + 1].values
        result[i] = calculate_residuals(window_y, window_x)

    return pd.Series(result, index=df1_group.index)


def REGRESI(df1: pd.DataFrame, df2: pd.DataFrame, p: int = 5, n_jobs: int = -1):
    """
    Rolling residual of df1 on df2.
    """
    
    assert not (isinstance(df2, np.ndarray) and isinstance(df1, np.ndarray)), "df1 and df2 cannot both be np.ndarray; at least one must be DataFrame (e.g. $close)."
    if isinstance(df2, np.ndarray) or isinstance(df1, np.ndarray):
        if isinstance(df1, np.ndarray):
            df3 = df1
            df1 = df2
            df2 = df3
            p = min(len(df2), p)
        df1 = df1.fillna(0)
        df2 = pd.Series(df2[:p])
        
        df1_groups = list(df1.groupby('instrument'))
        
        results = Parallel(n_jobs=n_jobs)(
            delayed(rolling_residuals)(df1_group, df2, p)
            for _, df1_group in df1_groups
        )
        
        result = pd.concat(results)
        result = result.sort_index()
        return result
    
    else:
        if isinstance(df1.index, pd.MultiIndex) and not isinstance(df2.index, pd.MultiIndex):
            datetime_level = df1.index.get_level_values('datetime')
            df2_aligned = df2.reindex(datetime_level, method='ffill')
            df2_aligned.index = df1.index
            df2 = df2_aligned
        elif not df1.index.equals(df2.index):
            if isinstance(df1.index, pd.MultiIndex) and isinstance(df2.index, pd.MultiIndex):
                try:
                    df2 = df2.reindex(df1.index)
                except Exception:
                    assert df1.index.equals(df2.index), "df1 and df2 indices must align"
            else:
                assert df1.index.equals(df2.index), "df1 and df2 indices must align"

        if isinstance(df2.index, pd.MultiIndex) and 'instrument' in df2.index.names:
            fast = _fast_rolling_ols(df1, df2, p)
            if fast is not None:
                return fast[1]

        df1 = df1.fillna(0)
        df2 = df2.fillna(0)

        df1_groups = list(df1.groupby('instrument'))

        if isinstance(df2.index, pd.MultiIndex) and 'instrument' in df2.index.names:
            df2_groups = list(df2.groupby('instrument'))
            if len(df1_groups) != len(df2_groups):
                raise ValueError("df1 and df2 group counts must match.")
            results = Parallel(n_jobs=n_jobs)(
                delayed(rolling_residuals)(df1_group, df2_group, p)
                for (_, df1_group), (_, df2_group) in zip(df1_groups, df2_groups)
            )
        else:
            results = Parallel(n_jobs=n_jobs)(
                delayed(rolling_residuals)(df1_group, df2, p)
                for _, df1_group in df1_groups
            )
        
        result = pd.concat(results)
        result = result.sort_index()
        return result

        
# Math
@datatype_adapter
def EXP(df:pd.DataFrame):
    """
    Element-wise exp.
    """
    return df.apply(np.exp)

@datatype_adapter
def SQRT(df: pd.DataFrame):
    """Element-wise sqrt."""
    if isinstance(df, int):
        return np.sqrt(df)
    return df.apply(np.sqrt)

@datatype_adapter
def LOG(df: pd.DataFrame):
    """Natural logarithm of each input value."""
    return np.log(df)

@datatype_adapter
def LOG1P(df: pd.DataFrame):
    """ln(1 + x) of each input value, e.g. a log return from a simple return."""
    return np.log1p(df)

@datatype_adapter
def INV(df: pd.DataFrame):
    """Reciprocal (1/x)."""
    return 1 / df

@datatype_adapter
def POW(df:pd.DataFrame, n:int):
    """Element-wise power."""
    return np.power(df, n)

def FLOOR(df:pd.DataFrame):
    """Floor (round down)."""
    return df.apply(np.floor)

@datatype_adapter
def TS_ZSCORE(df: pd.DataFrame, p:int=5):
    assert isinstance(p, int), ValueError(f"TS_ZSCORE expects positive int, got {type(p).__name__}")
    # assert isinstance(df, pd.DataFrame), ValueError(f"TS_ZSCORE expects pd.DataFrame, got {type(df).__name__}")
    return (df - df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).mean())) / df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).std())

@datatype_adapter
def ZSCORE(df):
    mean = df.groupby('datetime').mean()
    std = df.groupby('datetime').std()
    zscore = (df - mean) / std
    return zscore

@datatype_adapter
def SCALE(df: pd.DataFrame, target_sum: float = 1.0):
    """Scale series so absolute sum equals target_sum."""
    abs_sum = ABS(df).groupby('datetime').sum()
    return df.multiply(target_sum).div(abs_sum, axis=0)


@datatype_adapter
def TS_MAD(df: pd.DataFrame, p: int = 5):
    """Rolling median absolute deviation (MAD = median(|X_i - median(X)|))."""
    def rolling_mad(window):
        median_val = np.median(window)
        abs_dev = np.abs(window - median_val)
        return np.median(abs_dev)
    
    return df.groupby('instrument').transform(
        lambda x: x.rolling(p, min_periods=1).apply(rolling_mad, raw=True)
    )


@datatype_adapter
def TS_QUANTILE(df: pd.DataFrame, p: int = 5, q: float = 0.5):
    """Rolling quantile. Auto-detects parameter order if swapped (q, p -> p, q)."""
    if isinstance(p, float) and 0 < p < 1 and isinstance(q, (int, float)) and q > 1:
        p, q = int(q), p
    p = int(p)
    q = float(q)
    assert 0 <= q <= 1, f"Quantile q must be in [0, 1], got {q}"
    assert p >= 1, f"Window p must >= 1, got {p}"
    return df.groupby('instrument').transform(lambda x: x.rolling(p, min_periods=1).quantile(q))

@datatype_adapter
def TS_PCTCHANGE(df: pd.DataFrame, p: int = 1):
    """Percentage change over p periods (default 1)."""
    assert p >= 0, ValueError("TS_PCTCHANGE period must be >= 0 (look-ahead bias)")
    return df.groupby('instrument').transform(lambda x: x.pct_change(periods=p, fill_method=None).fillna(0))


def ADD(df1, df2):
    """Add with index alignment."""
    return _arithmetic_with_alignment(df1, df2, np.add)

def SUBTRACT(df1, df2):
    """Subtract with index alignment."""
    return _arithmetic_with_alignment(df1, df2, np.subtract)

def MULTIPLY(df1, df2):
    """Multiply with index alignment."""
    return _arithmetic_with_alignment(df1, df2, np.multiply)

def DIVIDE(df1, df2):
    """Divide with index alignment."""
    return _arithmetic_with_alignment(df1, df2, np.divide)

def _arithmetic_with_alignment(df1, df2, op_func):
    """Arithmetic op with index alignment."""
    if not isinstance(df1, (pd.DataFrame, pd.Series)) and not isinstance(df2, (pd.DataFrame, pd.Series)):
        return op_func(df1, df2)
    
    if not isinstance(df1, (pd.DataFrame, pd.Series)):
        return op_func(df1, df2)
    if not isinstance(df2, (pd.DataFrame, pd.Series)):
        return op_func(df1, df2)
    
    if isinstance(df1.index, pd.MultiIndex) and not isinstance(df2.index, pd.MultiIndex):
        datetime_level = df1.index.get_level_values('datetime')
        if isinstance(df2, pd.DataFrame):
            df2_aligned = df2.reindex(datetime_level, method='ffill')
        else:
            df2_aligned = df2.reindex(datetime_level, method='ffill')
        df2_aligned.index = df1.index
        df2 = df2_aligned
    elif not isinstance(df1.index, pd.MultiIndex) and isinstance(df2.index, pd.MultiIndex):
        datetime_level = df2.index.get_level_values('datetime')
        if isinstance(df1, pd.DataFrame):
            df1_aligned = df1.reindex(datetime_level, method='ffill')
        else:
            df1_aligned = df1.reindex(datetime_level, method='ffill')
        df1_aligned.index = df2.index
        df1 = df1_aligned
    elif not df1.index.equals(df2.index):
        try:
            if isinstance(df1.index, pd.MultiIndex) and isinstance(df2.index, pd.MultiIndex):
                df2 = df2.reindex(df1.index)
            else:
                df2 = df2.reindex(df1.index)
        except Exception:
            pass
    
    try:
        result = op_func(df1, df2)
    except (ValueError, TypeError) as e:
        if 'identically-labeled' in str(e) or 'Can only compare' in str(e) or 'index' in str(e).lower():
            if isinstance(df1.index, pd.MultiIndex) and isinstance(df2.index, pd.MultiIndex):
                df2 = df2.reindex(df1.index, fill_value=0)
            elif isinstance(df1.index, pd.MultiIndex):
                datetime_level = df1.index.get_level_values('datetime')
                df2 = df2.reindex(datetime_level, method='ffill')
                df2.index = df1.index
            result = op_func(df1, df2)
        else:
            raise
    
    return result
    
def AND(df1, df2):
    """Logical AND with index alignment."""
    df1_aligned, df2_aligned = _align_for_operation(df1, df2)
    return np.bitwise_and(df1_aligned.astype(np.bool_), df2_aligned.astype(np.bool_))

def OR(df1, df2):
    """Logical OR with index alignment."""
    df1_aligned, df2_aligned = _align_for_operation(df1, df2)
    return np.bitwise_or(df1_aligned.astype(np.bool_), df2_aligned.astype(np.bool_))

def WHERE(condition, true_value, false_value):
    """Conditional expression (WHERE) with index alignment."""
    
    if isinstance(condition, (pd.DataFrame, pd.Series)):
        target_index = condition.index
    elif isinstance(true_value, (pd.DataFrame, pd.Series)):
        target_index = true_value.index
    elif isinstance(false_value, (pd.DataFrame, pd.Series)):
        target_index = false_value.index
    else:
        return np.where(condition, true_value, false_value)
    
    if isinstance(true_value, (pd.DataFrame, pd.Series)) and not true_value.index.equals(target_index):
        if isinstance(target_index, pd.MultiIndex) and not isinstance(true_value.index, pd.MultiIndex):
            datetime_level = target_index.get_level_values('datetime')
            true_value = true_value.reindex(datetime_level, method='ffill')
            true_value.index = target_index
        else:
            true_value = true_value.reindex(target_index, fill_value=0)
    
    if isinstance(false_value, (pd.DataFrame, pd.Series)) and not false_value.index.equals(target_index):
        if isinstance(target_index, pd.MultiIndex) and not isinstance(false_value.index, pd.MultiIndex):
            datetime_level = target_index.get_level_values('datetime')
            false_value = false_value.reindex(datetime_level, method='ffill')
            false_value.index = target_index
        else:
            false_value = false_value.reindex(target_index, fill_value=0)
    
    if isinstance(condition, (pd.DataFrame, pd.Series)) and not condition.index.equals(target_index):
        condition = condition.reindex(target_index, fill_value=False)
    
    result = np.where(condition, true_value, false_value)
    
    if isinstance(result, np.ndarray) and isinstance(target_index, pd.MultiIndex):
        result = pd.Series(result, index=target_index)
    elif isinstance(result, np.ndarray) and isinstance(target_index, pd.Index):
        result = pd.Series(result, index=target_index)
    
    return result

def _align_for_operation(df1, df2):
    """Align two DataFrame/Series indices for binary ops."""
    if not isinstance(df1, (pd.DataFrame, pd.Series)) and not isinstance(df2, (pd.DataFrame, pd.Series)):
        return df1, df2
    
    if not isinstance(df1, (pd.DataFrame, pd.Series)):
        return df1, df2
    if not isinstance(df2, (pd.DataFrame, pd.Series)):
        return df1, df2
    
    if isinstance(df1.index, pd.MultiIndex) and not isinstance(df2.index, pd.MultiIndex):
        datetime_level = df1.index.get_level_values('datetime')
        if isinstance(df2, pd.DataFrame):
            df2_aligned = df2.reindex(datetime_level, method='ffill')
        else:
            df2_aligned = df2.reindex(datetime_level, method='ffill')
        df2_aligned.index = df1.index
        return df1, df2_aligned
    elif not isinstance(df1.index, pd.MultiIndex) and isinstance(df2.index, pd.MultiIndex):
        datetime_level = df2.index.get_level_values('datetime')
        if isinstance(df1, pd.DataFrame):
            df1_aligned = df1.reindex(datetime_level, method='ffill')
        else:
            df1_aligned = df1.reindex(datetime_level, method='ffill')
        df1_aligned.index = df2.index
        return df1_aligned, df2
    elif not df1.index.equals(df2.index):
        try:
            if isinstance(df1.index, pd.MultiIndex) and isinstance(df2.index, pd.MultiIndex):
                df2_aligned = df2.reindex(df1.index)
                return df1, df2_aligned
            else:
                df2_aligned = df2.reindex(df1.index)
                return df1, df2_aligned
        except Exception:
            return df1, df2
    
    return df1, df2

def GT(df1, df2):
    """Greater than with index alignment."""
    return _compare_with_alignment(df1, df2, operator.gt)

def LT(df1, df2):
    """Less than with index alignment."""
    return _compare_with_alignment(df1, df2, operator.lt)

def GE(df1, df2):
    """Greater or equal with index alignment."""
    return _compare_with_alignment(df1, df2, operator.ge)

def LE(df1, df2):
    """Less or equal with index alignment."""
    return _compare_with_alignment(df1, df2, operator.le)

def EQ(df1, df2):
    """Equal with index alignment."""
    return _compare_with_alignment(df1, df2, operator.eq)

def NE(df1, df2):
    """Not equal with index alignment."""
    return _compare_with_alignment(df1, df2, operator.ne)

def _compare_with_alignment(df1, df2, op_func):
    """Compare two DataFrame/Series with index alignment."""
    
    if not isinstance(df1, (pd.DataFrame, pd.Series)) and not isinstance(df2, (pd.DataFrame, pd.Series)):
        return op_func(df1, df2)
    
    if not isinstance(df1, (pd.DataFrame, pd.Series)):
        return op_func(df2, df1) if op_func in [operator.lt, operator.le] else op_func(df1, df2)
    if not isinstance(df2, (pd.DataFrame, pd.Series)):
        return op_func(df1, df2)
    
    if isinstance(df1.index, pd.MultiIndex) and not isinstance(df2.index, pd.MultiIndex):
        datetime_level = df1.index.get_level_values('datetime')
        if isinstance(df2, pd.DataFrame):
            df2_aligned = df2.reindex(datetime_level, method='ffill')
        else:
            df2_aligned = df2.reindex(datetime_level, method='ffill')
        df2_aligned.index = df1.index
        df2 = df2_aligned
    elif not isinstance(df1.index, pd.MultiIndex) and isinstance(df2.index, pd.MultiIndex):
        datetime_level = df2.index.get_level_values('datetime')
        if isinstance(df1, pd.DataFrame):
            df1_aligned = df1.reindex(datetime_level, method='ffill')
        else:
            df1_aligned = df1.reindex(datetime_level, method='ffill')
        df1_aligned.index = df2.index
        df1 = df1_aligned
    elif not df1.index.equals(df2.index):
        try:
            if isinstance(df1.index, pd.MultiIndex) and isinstance(df2.index, pd.MultiIndex):
                df2 = df2.reindex(df1.index)
            else:
                df2 = df2.reindex(df1.index)
        except Exception:
            pass
    
    try:
        result = op_func(df1, df2)
    except (ValueError, TypeError) as e:
        if 'identically-labeled' in str(e) or 'Can only compare' in str(e):
            if isinstance(df1.index, pd.MultiIndex) and isinstance(df2.index, pd.MultiIndex):
                df2 = df2.reindex(df1.index, fill_value=0)
            elif isinstance(df1.index, pd.MultiIndex):
                datetime_level = df1.index.get_level_values('datetime')
                df2 = df2.reindex(datetime_level, method='ffill')
                df2.index = df1.index
            result = op_func(df1, df2)
        else:
            raise
    
    return result



def MACD(price_df, short_window=12, long_window=26):
    """MACD indicator (short EMA - long EMA)."""
    short_ema = EMA(price_df, short_window)
    long_ema = EMA(price_df, long_window)
    macd = short_ema - long_ema
    return macd


def RSI(price_df, window=14):
    """RSI (Relative Strength Index)."""
    price_change = DELTA(price_df, 1)
    up = (price_change > 0) * price_change
    down = (price_change < 0) * ABS(price_change)
    avg_up = EMA(up, window)
    avg_down = EMA(down, window)
    rsi = 100 - (100 / (1 + (avg_up / avg_down)))
    return rsi




def _calculate_rolling_mean(group_data):
    """Dynamic rolling mean for one group."""
    price_group, window_group, group_name = group_data
    result = pd.Series(index=price_group.index, dtype=float)
    
    for i in range(len(price_group)):
        curr_window = int(window_group.iloc[i].values)
        if curr_window < 1:
            curr_window = 1
        if i < curr_window:
            result.iloc[i] = price_group.iloc[:i+1].mean()
        else:
            result.iloc[i] = price_group.iloc[i-curr_window+1:i+1].mean()
    
    return group_name, result

def _calculate_rolling_std(group_data):
    """Dynamic rolling std for one group."""
    price_group, window_group, group_name = group_data
    result = pd.Series(index=price_group.index, dtype=float)
    
    for i in range(len(price_group)):
        curr_window = int(window_group.iloc[i].values)
        if curr_window < 1:
            curr_window = 1
        if i < curr_window:
            result.iloc[i] = price_group.iloc[:i+1].std()
        else:
            result.iloc[i] = price_group.iloc[i-curr_window+1:i+1].std()
    
    return group_name, result



@datatype_adapter
def BB_MIDDLE(price_df, window, n_jobs=-1):
    """Bollinger Band middle (supports dynamic window, parallel)."""
    if isinstance(window, (int, float)):
        return price_df.groupby('instrument').transform(lambda x: x.rolling(int(window), min_periods=1).mean())
    else:
        window.index = price_df.index
        groups_data = [
            (price_group, 
             window.xs(group_name, level='instrument'), 
             group_name)
            for group_name, price_group in price_df.groupby('instrument')
        ]
        
        results = Parallel(n_jobs=n_jobs)(
            delayed(_calculate_rolling_mean)(group_data)
            for group_data in groups_data
        )
        
        final_result = pd.concat([result for _, result in sorted(results, key=lambda x: x[0])])
        return final_result

@datatype_adapter
def BB_UPPER(price_df, window, n_jobs=-1):
    """Bollinger Band upper (supports dynamic window, parallel)."""
    
    if isinstance(window, (int, float)):
        middle_band = BB_MIDDLE(price_df, window, n_jobs)
        std = price_df.groupby('instrument').transform(lambda x: x.rolling(int(window), min_periods=1).std())
    else:
        window.index = price_df.index
        middle_band = BB_MIDDLE(price_df, window, n_jobs)
        groups_data = [
            (price_group, 
             window.xs(group_name, level='instrument'), 
             group_name)
            for group_name, price_group in price_df.groupby('instrument')
        ]
        
        results = Parallel(n_jobs=n_jobs)(
            delayed(_calculate_rolling_std)(group_data)
            for group_data in groups_data
        )
        
        std = pd.concat([result for _, result in sorted(results, key=lambda x: x[0])])
    
    return middle_band + std

@datatype_adapter
def BB_LOWER(price_df, window, n_jobs=-1):
    """Bollinger Band lower (supports dynamic window, parallel)."""
    
    if isinstance(window, (int, float)):
        middle_band = BB_MIDDLE(price_df, window, n_jobs)
        std = price_df.groupby('instrument').transform(lambda x: x.rolling(int(window), min_periods=1).std())
    else:
        window.index = price_df.index
        middle_band = BB_MIDDLE(price_df, window, n_jobs)
        groups_data = [
            (price_group, 
             window.xs(group_name, level='instrument'), 
             group_name)
            for group_name, price_group in price_df.groupby('instrument')
        ]
        
        results = Parallel(n_jobs=n_jobs)(
            delayed(_calculate_rolling_std)(group_data)
            for group_data in groups_data
        )
        
        std = pd.concat([result for _, result in sorted(results, key=lambda x: x[0])])
    
    return middle_band - std
