def safe_signal(signal, key, default=None):
    if signal is None:
        return default
    if isinstance(signal, dict):
        return signal.get(key, default)
    return getattr(signal, key, default)
