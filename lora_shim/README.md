Заглушка `scipy.signal` на numpy.

Нужна только для локального запуска декодера `meshtastic-rtlsdr-decoder`
на машине, где нет настоящего scipy (или его сборка не подходит под CPU).
Подменяет два вызова:

- `firwin(numtaps, cutoff, fs=...)` - FIR-фильтр по методу окон (Хэмминг);
- `oaconvolve(a, b, mode="valid")` - быстрая свёртка через FFT.

Использование:

```bash
PYTHONPATH=/path/to/rtl-sdr-meshtastic/lora_shim python3 mesh_sdr.py ...
```

На VDS не нужна: там стоят системные numpy/scipy.
