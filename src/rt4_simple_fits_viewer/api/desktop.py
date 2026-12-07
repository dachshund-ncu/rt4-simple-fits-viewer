"""Desktop export and color-scale conventions applied to SALSA samples."""

from math import hypot, isfinite, sqrt


def spectral_rms(samples, count=None):
    """RT4SV++ default RMS windows, using one-based inclusive channel bounds."""
    if count is None:
        count = len(samples)
    if count < 2:
        return None
    if count >= 1948:
        first, last, right_first, right_last = 100, 400, 1648, 1948
    else:
        first = max(1, count * 100 // 2048)
        last = min(count // 2, max(first, count * 400 // 2048))
        right_first, right_last = count + 1 - last, count + 1 - first
    windows = [float(value) for window in (
        samples[first - 1:last], samples[right_first - 1:right_last]
    ) for value in window]
    if not all(map(isfinite, windows)):
        return None
    denominator = len(windows) - 1
    squares = sum(value * value for value in windows)
    if isfinite(squares):
        return sqrt(squares / denominator)
    divisor = sqrt(denominator)
    result = hypot(*(value / divisor for value in windows))
    return result if isfinite(result) else None
