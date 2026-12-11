import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/data/models/order_model.dart';

void main() {
  group('OrderBookItemModel Regression Tests', () {
    // =======================================================================
    // A. ACTION NORMALIZATION
    // =======================================================================
    test('A. Action normalization strictly maps BUY and SELL and safe-guards all invalid values', () {
      expect(OrderBookItemModel.fromJson({'action': 'BUY'}).action, equals('BUY'));
      expect(OrderBookItemModel.fromJson({'action': 'Buy'}).action, equals('BUY'));
      expect(OrderBookItemModel.fromJson({'action': '  BUY  '}).action, equals('BUY'));
      expect(OrderBookItemModel.fromJson({'action': 'SELL'}).action, equals('SELL'));
      expect(OrderBookItemModel.fromJson({'action': 'Sell'}).action, equals('SELL'));
      expect(OrderBookItemModel.fromJson({'action': '  sell  '}).action, equals('SELL'));

      // Non-BUY/SELL must evaluate strictly to UNKNOWN
      expect(OrderBookItemModel.fromJson({'action': null}).action, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({}).action, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({'action': ''}).action, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({'action': '   '}).action, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({'action': 'INVALID'}).action, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({'action': 'B'}).action, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({'action': 'S'}).action, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({'action': 123}).action, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({'action': true}).action, equals('UNKNOWN'));
    });

    // =======================================================================
    // B. STATUS NORMALIZATION
    // =======================================================================
    test('B. Status normalization maps all verified lifecycle states and preserves unmapped strings', () {
      final statuses = [
        'OPEN',
        'PENDING',
        'TRIGGER_PENDING',
        'PARTIALLY_FILLED',
        'COMPLETE',
        'COMPLETED',
        'CANCELLED',
        'REJECTED',
        'UNKNOWN',
      ];
      for (final s in statuses) {
        expect(OrderBookItemModel.fromJson({'status': s}).status, equals(s));
        expect(OrderBookItemModel.fromJson({'status': s.toLowerCase()}).status, equals(s));
      }

      // Missing or null must evaluate to UNKNOWN, never defaulting to PENDING
      expect(OrderBookItemModel.fromJson({}).status, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({'status': null}).status, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({'status': ''}).status, equals('UNKNOWN'));
      expect(OrderBookItemModel.fromJson({'status': '   '}).status, equals('UNKNOWN'));

      // Unrecognized non-empty status is preserved in uppercase without lifecycle conversion
      expect(OrderBookItemModel.fromJson({'status': 'gateway_custom_status'}).status, equals('GATEWAY_CUSTOM_STATUS'));
      expect(OrderBookItemModel.fromJson({'status': 'EXCHANGE_QUEUED'}).status, equals('EXCHANGE_QUEUED'));
    });

    // =======================================================================
    // C. EXECUTION TELEMETRY
    // =======================================================================
    test('C. Execution telemetry parses BUY complete and SELL partial examples accurately', () {
      // Complete BUY order
      final buyOrder = OrderBookItemModel.fromJson({
        'order_id': 'ORD_BUY_101',
        'symbol': 'TCS',
        'action': 'BUY',
        'quantity': 100,
        'order_type': 'LIMIT',
        'price': 3500.0,
        'trigger_price': 0.0,
        'status': 'COMPLETE',
        'timestamp': '2026-11-20T21:00:00',
        'filled_qty': 100,
        'pending_qty': 0,
        'average_price': 3500.50,
        'raw_status': 'Executed',
      });
      expect(buyOrder.action, equals('BUY'));
      expect(buyOrder.filledQty, equals(100));
      expect(buyOrder.pendingQty, equals(0));
      expect(buyOrder.averagePrice, equals(3500.50));
      expect(buyOrder.rawStatus, equals('Executed'));

      // Partial SELL order
      final sellOrder = OrderBookItemModel.fromJson({
        'order_id': 'ORD_SELL_202',
        'symbol': 'INFY',
        'action': 'SELL',
        'quantity': 50,
        'order_type': 'LIMIT',
        'price': 1450.0,
        'trigger_price': 0.0,
        'status': 'PARTIALLY_FILLED',
        'timestamp': '2026-11-20T21:00:00',
        'filled_qty': 20,
        'pending_qty': 30,
        'average_price': 1450.25,
        'raw_status': 'Partially Filled',
      });
      expect(sellOrder.action, equals('SELL'));
      expect(sellOrder.filledQty, equals(20));
      expect(sellOrder.pendingQty, equals(30));
      expect(sellOrder.averagePrice, equals(1450.25));
      expect(sellOrder.rawStatus, equals('Partially Filled'));
    });

    // =======================================================================
    // D. NULL HANDLING
    // =======================================================================
    test('D. Optional telemetry fields remain strictly null when absent or null in wire payload', () {
      final item = OrderBookItemModel.fromJson({
        'order_id': 'ORD_MIN',
        'symbol': 'SBIN',
        'action': 'BUY',
        'quantity': 10,
        'status': 'OPEN',
      });
      expect(item.filledQty, isNull);
      expect(item.pendingQty, isNull);
      expect(item.averagePrice, isNull);
      expect(item.rawStatus, isNull);

      final explicitNullItem = OrderBookItemModel.fromJson({
        'filled_qty': null,
        'pending_qty': null,
        'average_price': null,
        'raw_status': null,
      });
      expect(explicitNullItem.filledQty, isNull);
      expect(explicitNullItem.pendingQty, isNull);
      expect(explicitNullItem.averagePrice, isNull);
      expect(explicitNullItem.rawStatus, isNull);
    });

    // =======================================================================
    // E. SAFE NUMERIC PARSING
    // =======================================================================
    test('E. Safe numeric parsing accepts valid integral quantities and finite prices, rejecting invalid values', () {
      // Optional integer quantities
      expect(OrderBookItemModel.fromJson({'filled_qty': 40}).filledQty, equals(40));
      expect(OrderBookItemModel.fromJson({'filled_qty': 40.0}).filledQty, equals(40));
      expect(OrderBookItemModel.fromJson({'filled_qty': '40'}).filledQty, equals(40));
      expect(OrderBookItemModel.fromJson({'filled_qty': 40.5}).filledQty, isNull); // No silent truncation
      expect(OrderBookItemModel.fromJson({'filled_qty': -1}).filledQty, isNull);
      expect(OrderBookItemModel.fromJson({'filled_qty': double.nan}).filledQty, isNull);
      expect(OrderBookItemModel.fromJson({'filled_qty': double.infinity}).filledQty, isNull);
      expect(OrderBookItemModel.fromJson({'filled_qty': true}).filledQty, isNull);
      expect(OrderBookItemModel.fromJson({'filled_qty': 'INVALID'}).filledQty, isNull);

      // Average price
      expect(OrderBookItemModel.fromJson({'average_price': 1500.5}).averagePrice, equals(1500.5));
      expect(OrderBookItemModel.fromJson({'average_price': 1500}).averagePrice, equals(1500.0));
      expect(OrderBookItemModel.fromJson({'average_price': '1500.5'}).averagePrice, equals(1500.5));
      expect(OrderBookItemModel.fromJson({'average_price': null}).averagePrice, isNull);
      expect(OrderBookItemModel.fromJson({'average_price': double.nan}).averagePrice, isNull);
      expect(OrderBookItemModel.fromJson({'average_price': double.infinity}).averagePrice, isNull);
      expect(OrderBookItemModel.fromJson({'average_price': -10.0}).averagePrice, isNull);
      expect(OrderBookItemModel.fromJson({'average_price': 'INVALID'}).averagePrice, isNull);
    });

    // =======================================================================
    // F. CONSTRUCTOR COMPATIBILITY
    // =======================================================================
    test('F. Existing constructor calls without telemetry parameters compile and maintain defaults', () {
      final legacy = OrderBookItemModel(
        orderId: 'ORD_LEGACY_001',
        symbol: 'RELIANCE',
        action: 'BUY',
        quantity: 25,
        orderType: 'MARKET',
        price: 2500.0,
        triggerPrice: 0.0,
        status: 'OPEN',
        timestamp: '2026-11-20T21:00:00',
      );
      expect(legacy.orderId, equals('ORD_LEGACY_001'));
      expect(legacy.symbol, equals('RELIANCE'));
      expect(legacy.action, equals('BUY'));
      expect(legacy.quantity, equals(25));
      expect(legacy.orderType, equals('MARKET'));
      expect(legacy.price, equals(2500.0));
      expect(legacy.triggerPrice, equals(0.0));
      expect(legacy.status, equals('OPEN'));
      expect(legacy.timestamp, equals('2026-11-20T21:00:00'));
      expect(legacy.filledQty, isNull);
      expect(legacy.pendingQty, isNull);
      expect(legacy.averagePrice, isNull);
      expect(legacy.rawStatus, isNull);
    });

    // =======================================================================
    // G. EXISTING MODEL REGRESSION
    // =======================================================================
    test('G. Baseline fields and fallback defaults preserve existing behavior', () {
      final defaultItem = OrderBookItemModel.fromJson({});
      expect(defaultItem.orderId, equals(''));
      expect(defaultItem.symbol, equals(''));
      expect(defaultItem.action, equals('UNKNOWN')); // hardened from default BUY
      expect(defaultItem.quantity, equals(0));
      expect(defaultItem.orderType, equals('MARKET'));
      expect(defaultItem.price, equals(0.0));
      expect(defaultItem.triggerPrice, equals(0.0));
      expect(defaultItem.status, equals('UNKNOWN')); // hardened from default PENDING
      expect(defaultItem.timestamp, equals(''));
      expect(defaultItem.filledQty, isNull);
      expect(defaultItem.pendingQty, isNull);
      expect(defaultItem.averagePrice, isNull);
      expect(defaultItem.rawStatus, isNull);
    });
  });
}
