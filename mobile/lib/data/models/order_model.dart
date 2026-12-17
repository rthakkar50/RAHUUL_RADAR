class OrderPreviewModel {
  final String symbol;
  final String exchange;
  final String action;
  final String orderType;
  final String product;
  final int quantity;
  final double price;
  final double triggerPrice;
  final double tradeValue;
  final double estimatedMargin;
  final double brokerage;
  final double taxesAndCharges;
  final double totalCost;
  final String timestamp;

  OrderPreviewModel({
    required this.symbol,
    required this.exchange,
    required this.action,
    required this.orderType,
    required this.product,
    required this.quantity,
    required this.price,
    required this.triggerPrice,
    required this.tradeValue,
    required this.estimatedMargin,
    required this.brokerage,
    required this.taxesAndCharges,
    required this.totalCost,
    required this.timestamp,
  });

  factory OrderPreviewModel.fromJson(Map<String, dynamic> json) {
    return OrderPreviewModel(
      symbol: json['symbol'] ?? '',
      exchange: json['exchange'] ?? 'NSE',
      action: json['action'] ?? 'BUY',
      orderType: json['order_type'] ?? 'MARKET',
      product: json['product'] ?? 'INTRADAY',
      quantity: (json['quantity'] ?? 0) as int,
      price: (json['price'] ?? 0.0).toDouble(),
      triggerPrice: (json['trigger_price'] ?? 0.0).toDouble(),
      tradeValue: (json['trade_value'] ?? 0.0).toDouble(),
      estimatedMargin: (json['estimated_margin'] ?? 0.0).toDouble(),
      brokerage: (json['brokerage'] ?? 0.0).toDouble(),
      taxesAndCharges: (json['taxes_and_charges'] ?? 0.0).toDouble(),
      totalCost: (json['total_cost'] ?? 0.0).toDouble(),
      timestamp: json['timestamp'] ?? '',
    );
  }
}

class OrderExecutionResultModel {
  final bool success;
  final String orderId;
  final String status;
  final String symbol;
  final String action;
  final int quantity;
  final double price;
  final String auditId;
  final double latencyMs;
  final String timestamp;

  OrderExecutionResultModel({
    required this.success,
    required this.orderId,
    required this.status,
    required this.symbol,
    required this.action,
    required this.quantity,
    required this.price,
    required this.auditId,
    required this.latencyMs,
    required this.timestamp,
  });

  factory OrderExecutionResultModel.fromJson(Map<String, dynamic> json) {
    return OrderExecutionResultModel(
      success: json['success'] ?? false,
      orderId: json['order_id'] ?? '',
      status: json['status'] ?? 'OPEN',
      symbol: json['symbol'] ?? '',
      action: json['action'] ?? '',
      quantity: (json['quantity'] ?? 0) as int,
      price: (json['price'] ?? 0.0).toDouble(),
      auditId: json['audit_id'] ?? '',
      latencyMs: (json['latency_ms'] ?? 0.0).toDouble(),
      timestamp: json['timestamp'] ?? '',
    );
  }
}

class OrderBookItemModel {
  final String orderId;
  final String symbol;
  final String action;
  final int quantity;
  final String orderType;
  final double price;
  final double triggerPrice;
  final String status;
  final String timestamp;
  final int? filledQty;
  final int? pendingQty;
  final double? averagePrice;
  final String? rawStatus;

  OrderBookItemModel({
    required this.orderId,
    required this.symbol,
    required this.action,
    required this.quantity,
    required this.orderType,
    required this.price,
    required this.triggerPrice,
    required this.status,
    required this.timestamp,
    this.filledQty,
    this.pendingQty,
    this.averagePrice,
    this.rawStatus,
  });

  static String _parseAction(dynamic raw) {
    if (raw == null || raw is! String) return 'UNKNOWN';
    final trimmed = raw.trim().toUpperCase();
    if (trimmed == 'BUY') return 'BUY';
    if (trimmed == 'SELL') return 'SELL';
    return 'UNKNOWN';
  }

  static String _parseStatus(dynamic raw) {
    if (raw == null || raw is! String) return 'UNKNOWN';
    final trimmed = raw.trim();
    if (trimmed.isEmpty) return 'UNKNOWN';
    return trimmed.toUpperCase();
  }

  static int? _parseOptionalInt(dynamic val) {
    if (val == null || val is bool) return null;
    if (val is num) {
      if (val.isNaN || val.isInfinite || val < 0) return null;
      if (val is int) return val;
      if (val == val.truncateToDouble()) return val.toInt();
      return null;
    }
    if (val is String) {
      final s = val.trim();
      if (s.isEmpty) return null;
      final parsedNum = num.tryParse(s);
      if (parsedNum == null ||
          parsedNum.isNaN ||
          parsedNum.isInfinite ||
          parsedNum < 0) {
        return null;
      }
      if (parsedNum == parsedNum.truncateToDouble()) return parsedNum.toInt();
      return null;
    }
    return null;
  }

  static double? _parseOptionalDouble(dynamic val) {
    if (val == null || val is bool) return null;
    if (val is num) {
      if (val.isNaN || val.isInfinite || val < 0) return null;
      return val.toDouble();
    }
    if (val is String) {
      final s = val.trim();
      if (s.isEmpty) return null;
      final parsed = double.tryParse(s);
      if (parsed == null || parsed.isNaN || parsed.isInfinite || parsed < 0) {
        return null;
      }
      return parsed;
    }
    return null;
  }

  static String? _parseRawStatus(dynamic val) {
    if (val == null || val is! String) return null;
    final trimmed = val.trim();
    return trimmed.isEmpty ? null : trimmed;
  }

  factory OrderBookItemModel.fromJson(Map<String, dynamic> json) {
    return OrderBookItemModel(
      orderId: json['order_id']?.toString() ?? '',
      symbol: json['symbol']?.toString() ?? '',
      action: _parseAction(json['action']),
      quantity: _parseOptionalInt(json['quantity']) ?? 0,
      orderType: json['order_type']?.toString().toUpperCase() ?? 'MARKET',
      price: _parseOptionalDouble(json['price']) ?? 0.0,
      triggerPrice: _parseOptionalDouble(json['trigger_price']) ?? 0.0,
      status: _parseStatus(json['status']),
      timestamp: json['timestamp']?.toString() ?? '',
      filledQty: _parseOptionalInt(json['filled_qty']),
      pendingQty: _parseOptionalInt(json['pending_qty']),
      averagePrice: _parseOptionalDouble(json['average_price']),
      rawStatus: _parseRawStatus(json['raw_status']),
    );
  }
}

class OrderBookResponseModel {
  final List<OrderBookItemModel> orders;
  final bool? brokerConnected;
  final String? status;
  final String? providerHealth;
  final String? message;

  const OrderBookResponseModel({
    required this.orders,
    this.brokerConnected,
    this.status,
    this.providerHealth,
    this.message,
  });

  bool get isConnected => brokerConnected == true;
  bool get isDisconnected => brokerConnected == false;
  bool get isConnectionUnknown => brokerConnected == null;
  bool get isHealthyConnected => brokerConnected == true && status == 'OK';

  static String? _parseOptionalUpperString(dynamic raw) {
    if (raw == null || raw is bool) return null;
    final trimmed = raw.toString().trim();
    if (trimmed.isEmpty) return null;
    return trimmed.toUpperCase();
  }

  static String? _parseOptionalMessage(dynamic raw) {
    if (raw == null || raw is bool) return null;
    final trimmed = raw.toString().trim();
    return trimmed.isEmpty ? null : trimmed;
  }

  factory OrderBookResponseModel.fromJson(Map<String, dynamic> json) {
    final rawConnected = json['broker_connected'];
    final bool? brokerConnected = rawConnected is bool ? rawConnected : null;

    final rawOrders = json['orders'];
    final List<OrderBookItemModel> parsedOrders;
    if (rawOrders == null) {
      parsedOrders = const [];
    } else if (rawOrders is List) {
      parsedOrders = rawOrders.map((item) {
        if (item is Map<String, dynamic>) {
          return OrderBookItemModel.fromJson(item);
        }
        if (item is Map) {
          return OrderBookItemModel.fromJson(Map<String, dynamic>.from(item));
        }
        throw const FormatException(
          'Invalid order book entry: expected JSON object',
        );
      }).toList();
    } else {
      throw const FormatException(
        'Invalid order book payload: "orders" must be a List',
      );
    }

    return OrderBookResponseModel(
      orders: parsedOrders,
      brokerConnected: brokerConnected,
      status: _parseOptionalUpperString(json['status']),
      providerHealth: _parseOptionalUpperString(json['provider_health']),
      message: _parseOptionalMessage(json['message']),
    );
  }
}
