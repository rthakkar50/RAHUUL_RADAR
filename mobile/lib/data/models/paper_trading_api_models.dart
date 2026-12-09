double? _parseDouble(dynamic raw) {
  if (raw == null || raw is bool) return null;
  if (raw is num) {
    return raw.isFinite ? raw.toDouble() : null;
  }
  if (raw is String) {
    final parsed = double.tryParse(raw.trim());
    return (parsed != null && parsed.isFinite) ? parsed : null;
  }
  return null;
}

int? _parseInt(dynamic raw) {
  if (raw == null || raw is bool) return null;
  if (raw is int) return raw;
  if (raw is num) {
    if (!raw.isFinite || raw != raw.truncateToDouble()) return null;
    return raw.toInt();
  }
  if (raw is String) {
    return int.tryParse(raw.trim());
  }
  return null;
}

bool? _parseBool(dynamic raw) {
  if (raw is bool) return raw;
  return null;
}

String? _parseString(dynamic raw) {
  if (raw == null) return null;
  if (raw is String) {
    final trimmed = raw.trim();
    return trimmed.isEmpty ? null : trimmed;
  }
  return null;
}

DateTime? _parseDateTime(dynamic raw) {
  if (raw is! String) return null;
  final trimmed = raw.trim();
  if (trimmed.isEmpty) return null;
  return DateTime.tryParse(trimmed);
}

List<T> _parseList<T>(
  dynamic raw,
  T Function(Map<String, dynamic>) fromJson,
) {
  if (raw is! List) return const [];
  final items = <T>[];
  for (final element in raw) {
    if (element is Map<String, dynamic>) {
      items.add(fromJson(element));
    } else if (element is Map) {
      items.add(fromJson(Map<String, dynamic>.from(element)));
    }
  }
  return List<T>.unmodifiable(items);
}

class PaperAccountModel {
  final double? startingCapital;
  final double? virtualCapital;
  final double? availableCash;
  final double? usedMargin;
  final double? buyingPower;
  final double? realizedPnl;
  final double? unrealizedPnl;
  final double? dailyPnl;
  final double? totalEquity;
  final double? overallReturnPct;
  final int? openPositionsCount;
  final int? closedPositionsCount;
  final bool? isPaperTrading;
  final bool? brokerOrderPlaced;

  const PaperAccountModel({
    this.startingCapital,
    this.virtualCapital,
    this.availableCash,
    this.usedMargin,
    this.buyingPower,
    this.realizedPnl,
    this.unrealizedPnl,
    this.dailyPnl,
    this.totalEquity,
    this.overallReturnPct,
    this.openPositionsCount,
    this.closedPositionsCount,
    this.isPaperTrading,
    this.brokerOrderPlaced,
  });

  factory PaperAccountModel.fromJson(Map<String, dynamic> json) {
    return PaperAccountModel(
      startingCapital: _parseDouble(json['starting_capital']),
      virtualCapital: _parseDouble(json['virtual_capital']),
      availableCash: _parseDouble(json['available_cash']),
      usedMargin: _parseDouble(json['used_margin']),
      buyingPower: _parseDouble(json['buying_power']),
      realizedPnl: _parseDouble(json['realized_pnl']),
      unrealizedPnl: _parseDouble(json['unrealized_pnl']),
      dailyPnl: _parseDouble(json['daily_pnl']),
      totalEquity: _parseDouble(json['total_equity']),
      overallReturnPct: _parseDouble(json['overall_return_pct']),
      openPositionsCount: _parseInt(json['open_positions_count']),
      closedPositionsCount: _parseInt(json['closed_positions_count']),
      isPaperTrading: _parseBool(json['is_paper_trading']),
      brokerOrderPlaced: _parseBool(json['broker_order_placed']),
    );
  }
}

class PaperPositionModel {
  final String? id;
  final String? symbol;
  final String? direction;
  final int? qty;
  final double? entryPrice;
  final double? cmp;
  final double? sl;
  final double? target;
  final double? target1;
  final double? target2;
  final double? target3;
  final double? unrealizedPnl;
  final double? realizedPnl;
  final double? usedMargin;
  final double? charges;
  final String? status;
  final DateTime? entryTime;
  final String? entryTimeRaw;
  final double? exitPrice;
  final DateTime? exitTime;
  final String? exitTimeRaw;

  const PaperPositionModel({
    this.id,
    this.symbol,
    this.direction,
    this.qty,
    this.entryPrice,
    this.cmp,
    this.sl,
    this.target,
    this.target1,
    this.target2,
    this.target3,
    this.unrealizedPnl,
    this.realizedPnl,
    this.usedMargin,
    this.charges,
    this.status,
    this.entryTime,
    this.entryTimeRaw,
    this.exitPrice,
    this.exitTime,
    this.exitTimeRaw,
  });

  factory PaperPositionModel.fromJson(Map<String, dynamic> json) {
    return PaperPositionModel(
      id: _parseString(json['id']),
      symbol: _parseString(json['symbol']),
      direction: _parseString(json['direction']),
      qty: _parseInt(json['qty']),
      entryPrice: _parseDouble(json['entry_price']),
      cmp: _parseDouble(json['cmp']),
      sl: _parseDouble(json['sl']),
      target: _parseDouble(json['target']),
      target1: _parseDouble(json['target_1']),
      target2: _parseDouble(json['target_2']),
      target3: _parseDouble(json['target_3']),
      unrealizedPnl: _parseDouble(json['unrealized_pnl']),
      realizedPnl: _parseDouble(json['realized_pnl']),
      usedMargin: _parseDouble(json['used_margin']),
      charges: _parseDouble(json['charges']),
      status: _parseString(json['status']),
      entryTime: _parseDateTime(json['entry_time']),
      entryTimeRaw: _parseString(json['entry_time']),
      exitPrice: _parseDouble(json['exit_price']),
      exitTime: _parseDateTime(json['exit_time']),
      exitTimeRaw: _parseString(json['exit_time']),
    );
  }
}

class PaperPositionsResponseModel {
  final List<PaperPositionModel> openPositions;
  final List<PaperPositionModel> closedPositions;
  final double? mtm;
  final double? realizedPnl;
  final double? unrealizedPnl;
  final bool? isPaperTrading;

  const PaperPositionsResponseModel({
    required this.openPositions,
    required this.closedPositions,
    this.mtm,
    this.realizedPnl,
    this.unrealizedPnl,
    this.isPaperTrading,
  });

  factory PaperPositionsResponseModel.fromJson(Map<String, dynamic> json) {
    return PaperPositionsResponseModel(
      openPositions: _parseList(json['open_positions'], PaperPositionModel.fromJson),
      closedPositions: _parseList(json['closed_positions'], PaperPositionModel.fromJson),
      mtm: _parseDouble(json['mtm']),
      realizedPnl: _parseDouble(json['realized_pnl']),
      unrealizedPnl: _parseDouble(json['unrealized_pnl']),
      isPaperTrading: _parseBool(json['is_paper_trading']),
    );
  }
}

class PaperJournalEntryModel {
  final String? id;
  final String? symbol;
  final String? signal;
  final double? entryPrice;
  final double? exitPrice;
  final double? sl;
  final double? target;
  final int? qty;
  final double? pnl;
  final String? tradeDate;
  final String? result;
  final bool? isPaperTrading;
  final String? strategy;
  final double? aiScore;
  final double? confidence;
  final double? scannerScore;
  final String? sector;
  final String? exitReason;

  const PaperJournalEntryModel({
    this.id,
    this.symbol,
    this.signal,
    this.entryPrice,
    this.exitPrice,
    this.sl,
    this.target,
    this.qty,
    this.pnl,
    this.tradeDate,
    this.result,
    this.isPaperTrading,
    this.strategy,
    this.aiScore,
    this.confidence,
    this.scannerScore,
    this.sector,
    this.exitReason,
  });

  factory PaperJournalEntryModel.fromJson(Map<String, dynamic> json) {
    return PaperJournalEntryModel(
      id: _parseString(json['id']),
      symbol: _parseString(json['symbol']),
      signal: _parseString(json['signal']),
      entryPrice: _parseDouble(json['entry_price']),
      exitPrice: _parseDouble(json['exit_price']),
      sl: _parseDouble(json['sl']),
      target: _parseDouble(json['target']),
      qty: _parseInt(json['qty']),
      pnl: _parseDouble(json['pnl']),
      tradeDate: _parseString(json['trade_date']),
      result: _parseString(json['result']),
      isPaperTrading: _parseBool(json['is_paper_trading']),
      strategy: _parseString(json['strategy']),
      aiScore: _parseDouble(json['ai_score']),
      confidence: _parseDouble(json['confidence']),
      scannerScore: _parseDouble(json['scanner_score']),
      sector: _parseString(json['sector']),
      exitReason: _parseString(json['exit_reason']),
    );
  }
}

class PaperJournalResponseModel {
  final List<PaperJournalEntryModel> journalEntries;
  final int? totalCount;

  const PaperJournalResponseModel({
    required this.journalEntries,
    this.totalCount,
  });

  factory PaperJournalResponseModel.fromJson(Map<String, dynamic> json) {
    return PaperJournalResponseModel(
      journalEntries: _parseList(json['journal_entries'], PaperJournalEntryModel.fromJson),
      totalCount: _parseInt(json['total_count']),
    );
  }
}

class PaperPerformanceModel {
  final int? totalTrades;
  final int? closedTrades;
  final int? openTrades;
  final int? winningTrades;
  final int? losingTrades;
  final double? winRate;
  final double? lossRate;
  final double? profitFactor;
  final double? averageWinner;
  final double? averageLoser;
  final double? expectancy;
  final double? maximumDrawdown;
  final double? sharpeRatio;
  final double? sortinoRatio;
  final double? largestWinner;
  final double? largestLoser;
  final bool? isPaperTrading;

  const PaperPerformanceModel({
    this.totalTrades,
    this.closedTrades,
    this.openTrades,
    this.winningTrades,
    this.losingTrades,
    this.winRate,
    this.lossRate,
    this.profitFactor,
    this.averageWinner,
    this.averageLoser,
    this.expectancy,
    this.maximumDrawdown,
    this.sharpeRatio,
    this.sortinoRatio,
    this.largestWinner,
    this.largestLoser,
    this.isPaperTrading,
  });

  factory PaperPerformanceModel.fromJson(Map<String, dynamic> json) {
    return PaperPerformanceModel(
      totalTrades: _parseInt(json['total_trades']),
      closedTrades: _parseInt(json['closed_trades']),
      openTrades: _parseInt(json['open_trades']),
      winningTrades: _parseInt(json['winning_trades']),
      losingTrades: _parseInt(json['losing_trades']),
      winRate: _parseDouble(json['win_rate']),
      lossRate: _parseDouble(json['loss_rate']),
      profitFactor: _parseDouble(json['profit_factor']),
      averageWinner: _parseDouble(json['average_winner']),
      averageLoser: _parseDouble(json['average_loser']),
      expectancy: _parseDouble(json['expectancy']),
      maximumDrawdown: _parseDouble(json['maximum_drawdown']),
      sharpeRatio: _parseDouble(json['sharpe_ratio']),
      sortinoRatio: _parseDouble(json['sortino_ratio']),
      largestWinner: _parseDouble(json['largest_winner']),
      largestLoser: _parseDouble(json['largest_loser']),
      isPaperTrading: _parseBool(json['is_paper_trading']),
    );
  }
}
