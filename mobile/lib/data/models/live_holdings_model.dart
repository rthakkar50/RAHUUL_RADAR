class LiveHoldingItemModel {
  final String symbol;
  final String? exchange;
  final int qty;
  final double avgPrice;
  final double ltp;
  final double? realizedPnl;
  final double? unrealizedPnl;
  final double? totalPnl;

  const LiveHoldingItemModel({
    required this.symbol,
    this.exchange,
    required this.qty,
    required this.avgPrice,
    required this.ltp,
    this.realizedPnl,
    this.unrealizedPnl,
    this.totalPnl,
  });

  static double? _parseOptionalDouble(dynamic raw) {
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

  factory LiveHoldingItemModel.fromJson(Map<String, dynamic> json) {
    final rawSymbol = json['symbol'];
    final symbol = rawSymbol is String ? rawSymbol.trim() : '';
    if (symbol.isEmpty) {
      throw const FormatException('Invalid live holding: missing symbol');
    }

    final rawQty = json['qty'];
    final int qty;
    if (rawQty is int) {
      qty = rawQty;
    } else if (rawQty is num &&
        rawQty.isFinite &&
        rawQty == rawQty.truncateToDouble()) {
      qty = rawQty.toInt();
    } else {
      throw const FormatException('Invalid live holding: invalid qty');
    }

    final avgPrice = _parseOptionalDouble(json['avg_price']);
    final ltp = _parseOptionalDouble(json['ltp']);
    if (avgPrice == null || ltp == null) {
      throw const FormatException('Invalid live holding: invalid price');
    }

    final rawExchange = json['exchange'];
    final String? exchange =
        (rawExchange is String && rawExchange.trim().isNotEmpty)
        ? rawExchange.trim().toUpperCase()
        : null;

    return LiveHoldingItemModel(
      symbol: symbol,
      exchange: exchange,
      qty: qty,
      avgPrice: avgPrice,
      ltp: ltp,
      realizedPnl: _parseOptionalDouble(json['realized_pnl']),
      unrealizedPnl: _parseOptionalDouble(json['unrealized_pnl']),
      totalPnl: _parseOptionalDouble(json['total_pnl']),
    );
  }
}

class LiveHoldingsResponseModel {
  final List<LiveHoldingItemModel> holdings;
  final bool? brokerConnected;
  final String? activeBroker;
  final String? status;
  final String? source;
  final String? providerHealth;
  final String? message;
  final double? timestamp;

  const LiveHoldingsResponseModel({
    required this.holdings,
    this.brokerConnected,
    this.activeBroker,
    this.status,
    this.source,
    this.providerHealth,
    this.message,
    this.timestamp,
  });

  bool get isVerifiedLive =>
      brokerConnected == true &&
      status == 'OK' &&
      source == 'LIVE_BROKER' &&
      providerHealth?.trim().toUpperCase() == 'HEALTHY';

  static String? _parseOptionalUpperString(dynamic raw) {
    if (raw == null || raw is bool) return null;
    final trimmed = raw.toString().trim();
    return trimmed.isEmpty ? null : trimmed.toUpperCase();
  }

  static String? _parseOptionalString(dynamic raw) {
    if (raw == null || raw is bool) return null;
    final trimmed = raw.toString().trim();
    return trimmed.isEmpty ? null : trimmed;
  }

  factory LiveHoldingsResponseModel.fromJson(Map<String, dynamic> json) {
    final rawConnected = json['broker_connected'];
    final bool? brokerConnected = rawConnected is bool ? rawConnected : null;

    final rawHoldings = json['holdings'];
    final List<LiveHoldingItemModel> parsedHoldings;
    if (rawHoldings == null) {
      parsedHoldings = const [];
    } else if (rawHoldings is List) {
      parsedHoldings = rawHoldings.map((item) {
        if (item is Map<String, dynamic>) {
          return LiveHoldingItemModel.fromJson(item);
        }
        if (item is Map) {
          return LiveHoldingItemModel.fromJson(Map<String, dynamic>.from(item));
        }
        throw const FormatException(
          'Invalid live holdings entry: expected JSON object',
        );
      }).toList();
    } else {
      throw const FormatException(
        'Invalid live holdings payload: "holdings" must be a List',
      );
    }

    final rawTs = json['timestamp'];
    final double? timestamp = (rawTs is num && rawTs.isFinite)
        ? rawTs.toDouble()
        : null;

    return LiveHoldingsResponseModel(
      holdings: parsedHoldings,
      brokerConnected: brokerConnected,
      activeBroker: _parseOptionalString(json['active_broker']),
      status: _parseOptionalUpperString(json['status']),
      source: _parseOptionalUpperString(json['source']),
      providerHealth: _parseOptionalUpperString(json['provider_health']),
      message: _parseOptionalString(json['message']),
      timestamp: timestamp,
    );
  }
}
