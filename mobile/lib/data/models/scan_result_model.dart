class ScanResultModel {
  static const Object _unset = Object();

  final String symbol;
  final String company;
  final String sector;
  final String? exchange;
  final String? status;
  final String? provider;
  final int? candleCount;
  final double? price;
  final String? signal;
  final String entryDecision;
  final double? score;
  final double? rawScore;
  final double? confidence;
  final String trend;
  final String volume;
  final String riskReward;
  final double? rsScore;
  final double? entry;
  final double? stopLoss;
  final double? target1;
  final double? target2;
  final double? target3;
  final String tradeGrade;
  final String riskGrade;
  final String timestamp;
  final List<String> whySelected;
  final List<String> reasons;
  final Map<String, dynamic> scores;
  final Map<String, dynamic> indicators;

  String get displaySignal {
    final sig = signal?.trim() ?? '';
    if (sig.isEmpty) {
      return entryDecision.isNotEmpty ? entryDecision : '--';
    }
    if (entryDecision.isNotEmpty &&
        entryDecision.toUpperCase() != sig.toUpperCase()) {
      return '$entryDecision | $sig';
    }
    return sig;
  }

  ScanResultModel({
    required this.symbol,
    required this.company,
    required this.sector,
    this.exchange,
    this.status,
    this.provider,
    this.candleCount,
    this.price,
    this.signal,
    this.entryDecision = '',
    this.score,
    this.rawScore,
    this.confidence,
    required this.trend,
    required this.volume,
    required this.riskReward,
    this.rsScore,
    this.entry,
    this.stopLoss,
    this.target1,
    this.target2,
    this.target3,
    required this.tradeGrade,
    required this.riskGrade,
    required this.timestamp,
    this.whySelected = const [],
    this.reasons = const [],
    this.scores = const {},
    this.indicators = const {},
  });

  static double? _parseNullableDouble(dynamic raw) {
    if (raw == null || raw is bool) return null;
    if (raw is num) {
      final val = raw.toDouble();
      return val.isFinite ? val : null;
    }
    if (raw is String) {
      final trimmed = raw.trim();
      if (trimmed.isEmpty) return null;
      final parsed = double.tryParse(trimmed);
      return (parsed != null && parsed.isFinite) ? parsed : null;
    }
    return null;
  }

  static int? _parseNullableInt(dynamic raw) {
    if (raw == null || raw is bool) return null;
    if (raw is int) return raw;
    if (raw is num) {
      final val = raw.toDouble();
      return val.isFinite ? val.toInt() : null;
    }
    if (raw is String) {
      return int.tryParse(raw.trim());
    }
    return null;
  }

  static String? _parseNullableString(dynamic raw) {
    if (raw == null) return null;
    final s = raw.toString().trim();
    return s.isEmpty ? null : s;
  }

  factory ScanResultModel.fromJson(Map<String, dynamic> json) {
    final p = _parseNullableDouble(json['Price'] ?? json['price']);
    String? rawSignal = _parseNullableString(json['Signal'] ?? json['signal']);
    String entryDec =
        _parseNullableString(
          json['Entry Decision'] ?? json['entry_decision'],
        ) ??
        '';

    // Backward compatibility: normalize legacy concatenated strings ("RETEST FIRST | BUY")
    if (rawSignal != null && rawSignal.contains(' | ')) {
      final parts = rawSignal.split(' | ');
      if (entryDec.isEmpty) {
        entryDec = parts[0].trim();
      }
      rawSignal = parts.length > 1 ? parts[1].trim() : null;
    }
    final String? sig = (rawSignal != null && rawSignal.isNotEmpty)
        ? rawSignal.toUpperCase()
        : null;
    final entryVal = _parseNullableDouble(json['Entry'] ?? json['entry']);

    final slVal = _parseNullableDouble(json['Stop Loss'] ?? json['sl']);
    final t1Val = _parseNullableDouble(json['Target 1'] ?? json['target_1']);
    final t2Val = _parseNullableDouble(json['Target 2'] ?? json['target_2']);
    final t3Val = _parseNullableDouble(json['Target 3'] ?? json['target_3']);

    final whyRaw = json['_why_selected'] ?? json['why_selected'];
    final List<String> whyList = (whyRaw is List)
        ? whyRaw.map((e) => e.toString()).toList()
        : <String>[];

    final reaRaw = json['_reasons'] ?? json['reasons'];
    final List<String> reaList = (reaRaw is List)
        ? reaRaw.map((e) => e.toString()).toList()
        : <String>[];

    final rawTs =
        _parseNullableString(json['Timestamp'] ?? json['timestamp']) ?? '';

    return ScanResultModel(
      symbol: (json['Symbol'] ?? json['symbol'])?.toString() ?? '',
      company: (json['Company'] ?? json['company'])?.toString() ?? '',
      sector: (json['Sector'] ?? json['sector'])?.toString() ?? 'GENERAL',
      exchange: _parseNullableString(json['Exchange'] ?? json['exchange']),
      status: _parseNullableString(json['Status'] ?? json['status']),
      provider: _parseNullableString(
        json['Provider'] ?? json['provider'] ?? json['data_provider'],
      ),
      candleCount: _parseNullableInt(
        json['Candle Count'] ?? json['candle_count'] ?? json['candles_count'],
      ),
      price: p,
      signal: sig,
      entryDecision: entryDec,
      score: _parseNullableDouble(json['Score'] ?? json['score']),
      rawScore: _parseNullableDouble(json['Raw Score'] ?? json['raw_score']),
      confidence: _parseNullableDouble(
        json['Confidence'] ?? json['confidence'],
      ),
      trend: (json['Trend'] ?? json['trend'])?.toString() ?? 'NEUTRAL',
      volume: (json['Volume'] ?? json['volume'])?.toString() ?? 'N/A',
      riskReward:
          (json['Risk Reward'] ?? json['risk_reward'])?.toString() ?? 'N/A',
      rsScore: _parseNullableDouble(json['RS Score'] ?? json['rs_score']),
      entry: entryVal,
      stopLoss: slVal,
      target1: t1Val,
      target2: t2Val,
      target3: t3Val,
      tradeGrade:
          (json['Trade Grade'] ?? json['trade_grade'])?.toString() ?? 'N/A',
      riskGrade:
          (json['Risk Grade'] ?? json['risk_grade'])?.toString() ?? 'UNKNOWN',
      timestamp: rawTs.isNotEmpty ? rawTs : 'UNAVAILABLE',
      whySelected: whyList,
      reasons: reaList,
      scores: Map<String, dynamic>.from(json['scores'] as Map? ?? {}),
      indicators: Map<String, dynamic>.from(json['indicators'] as Map? ?? {}),
    );
  }

  Map<String, dynamic> toJson() {
    return {
      'symbol': symbol,
      'company': company,
      'sector': sector,
      if (exchange != null) 'exchange': exchange,
      if (status != null) 'status': status,
      if (provider != null) 'provider': provider,
      if (candleCount != null) 'candle_count': candleCount,
      'price': price,
      'signal': signal,
      'entry_decision': entryDecision,
      'score': score,
      'raw_score': rawScore,
      'confidence': confidence,
      'trend': trend,
      'volume': volume,
      'risk_reward': riskReward,
      'rs_score': rsScore,
      'entry': entry,
      'sl': stopLoss,
      'target_1': target1,
      'target_2': target2,
      'target_3': target3,
      'trade_grade': tradeGrade,
      'risk_grade': riskGrade,
      'timestamp': timestamp,
      'why_selected': whySelected,
      'reasons': reasons,
      'scores': scores,
      'indicators': indicators,
    };
  }

  ScanResultModel copyWith({
    String? symbol,
    String? company,
    String? sector,
    Object? exchange = _unset,
    Object? status = _unset,
    Object? provider = _unset,
    Object? candleCount = _unset,
    Object? price = _unset,
    Object? signal = _unset,
    String? entryDecision,
    Object? score = _unset,
    Object? rawScore = _unset,
    Object? confidence = _unset,
    String? trend,
    String? volume,
    String? riskReward,
    Object? rsScore = _unset,
    Object? entry = _unset,
    Object? stopLoss = _unset,
    Object? target1 = _unset,
    Object? target2 = _unset,
    Object? target3 = _unset,
    String? tradeGrade,
    String? riskGrade,
    String? timestamp,
    List<String>? whySelected,
    List<String>? reasons,
    Map<String, dynamic>? scores,
    Map<String, dynamic>? indicators,
  }) {
    return ScanResultModel(
      symbol: symbol ?? this.symbol,
      company: company ?? this.company,
      sector: sector ?? this.sector,
      exchange: identical(exchange, _unset)
          ? this.exchange
          : exchange as String?,
      status: identical(status, _unset) ? this.status : status as String?,
      provider: identical(provider, _unset)
          ? this.provider
          : provider as String?,
      candleCount: identical(candleCount, _unset)
          ? this.candleCount
          : candleCount as int?,
      price: identical(price, _unset) ? this.price : price as double?,
      signal: identical(signal, _unset) ? this.signal : signal as String?,
      entryDecision: entryDecision ?? this.entryDecision,
      score: identical(score, _unset) ? this.score : score as double?,
      rawScore: identical(rawScore, _unset)
          ? this.rawScore
          : rawScore as double?,
      confidence: identical(confidence, _unset)
          ? this.confidence
          : confidence as double?,
      trend: trend ?? this.trend,
      volume: volume ?? this.volume,
      riskReward: riskReward ?? this.riskReward,
      rsScore: identical(rsScore, _unset) ? this.rsScore : rsScore as double?,
      entry: identical(entry, _unset) ? this.entry : entry as double?,
      stopLoss: identical(stopLoss, _unset)
          ? this.stopLoss
          : stopLoss as double?,
      target1: identical(target1, _unset) ? this.target1 : target1 as double?,
      target2: identical(target2, _unset) ? this.target2 : target2 as double?,
      target3: identical(target3, _unset) ? this.target3 : target3 as double?,
      tradeGrade: tradeGrade ?? this.tradeGrade,
      riskGrade: riskGrade ?? this.riskGrade,
      timestamp: timestamp ?? this.timestamp,
      whySelected: whySelected ?? this.whySelected,
      reasons: reasons ?? this.reasons,
      scores: scores ?? this.scores,
      indicators: indicators ?? this.indicators,
    );
  }
}
