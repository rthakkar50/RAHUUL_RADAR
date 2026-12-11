import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/data/models/order_model.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:mobile/presentation/screens/orders/order_book_screen.dart';

class _MockOrderRepository extends OrderRepository {
  Future<OrderBookResponseModel> Function() onFetchOrderBookWithStatus;
  Future<TradeBookResponseModel> Function() onFetchTradeBook;
  int orderBookCalls = 0;

  _MockOrderRepository({
    required this.onFetchOrderBookWithStatus,
    Future<TradeBookResponseModel> Function()? onFetchTradeBook,
  }) : onFetchTradeBook =
           onFetchTradeBook ??
           (() async => TradeBookResponseModel(
             trades: const [],
             brokerConnected: true,
             status: 'OK',
             providerHealth: 'HEALTHY',
           ));

  @override
  Future<OrderBookResponseModel> fetchOrderBookWithStatus() {
    orderBookCalls += 1;
    return onFetchOrderBookWithStatus();
  }

  @override
  Future<TradeBookResponseModel> fetchTradeBook() => onFetchTradeBook();
}

OrderBookItemModel _item({
  required String orderId,
  required String symbol,
  String status = 'OPEN',
  String action = 'BUY',
  String timestamp = '2026-12-02 10:00:00',
  int quantity = 10,
  int? filledQty = 0,
  int? pendingQty = 10,
}) {
  return OrderBookItemModel(
    orderId: orderId,
    symbol: symbol,
    action: action,
    quantity: quantity,
    orderType: 'LIMIT',
    price: 100.0,
    triggerPrice: 0.0,
    status: status,
    timestamp: timestamp,
    filledQty: filledQty,
    pendingQty: pendingQty,
  );
}

void main() {
  testWidgets('1. Connected Order Book renders orders and display-only UI', (
    tester,
  ) async {
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () async => OrderBookResponseModel(
        orders: [_item(orderId: 'ORD-1', symbol: 'RELIANCE')],
        brokerConnected: true,
        status: 'OK',
        providerHealth: 'HEALTHY',
      ),
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(find.text('RELIANCE'), findsOneWidget);
    expect(find.text('Cancel'), findsNothing);
    expect(find.text('Modify'), findsNothing);
  });

  testWidgets('2. Connected response with zero orders shows empty state', (
    tester,
  ) async {
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () async => const OrderBookResponseModel(
        orders: [],
        brokerConnected: true,
        status: 'OK',
        providerHealth: 'HEALTHY',
      ),
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(find.text('No open orders found in order book.'), findsOneWidget);
    expect(find.text('Retry Connection'), findsNothing);
  });

  testWidgets('3. brokerConnected=false shows disconnected state, not empty', (
    tester,
  ) async {
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () async => const OrderBookResponseModel(
        orders: [],
        brokerConnected: false,
        status: 'OK',
        message: 'Broker session disconnected.',
      ),
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(find.text('Paytm Money broker disconnected'), findsOneWidget);
    expect(find.text('Retry Connection'), findsOneWidget);
  });

  testWidgets('4. BROKER_AUTH_ERROR shows authentication required state', (
    tester,
  ) async {
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () async => const OrderBookResponseModel(
        orders: [],
        brokerConnected: false,
        status: 'BROKER_AUTH_ERROR',
        message: 'Active broker is not authenticated.',
      ),
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(find.text('Paytm Money authentication required'), findsOneWidget);
    expect(find.text('Retry Connection'), findsOneWidget);
  });

  testWidgets('5. Paytm session expired HTTP 401 shows explicit 401 state', (
    tester,
  ) async {
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () async => const OrderBookResponseModel(
        orders: [],
        brokerConnected: false,
        status: 'BROKER_AUTH_ERROR',
        message: 'Paytm session token expired (HTTP 401). Trading stopped.',
      ),
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(find.text('Paytm session token expired (HTTP 401)'), findsOneWidget);
    expect(find.text('Retry Connection'), findsOneWidget);
    expect(find.text('No open orders found in order book.'), findsNothing);
  });

  testWidgets('6. General network/API error shows error state without stacktrace', (
    tester,
  ) async {
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () async => throw Exception('Connection timed out'),
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(find.text('Unable to load live order book'), findsOneWidget);
    expect(find.text('Connection timed out'), findsOneWidget);
    expect(find.text('Retry Connection'), findsOneWidget);
  });

  testWidgets('7. Degraded provider state shows banner alongside orders', (
    tester,
  ) async {
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () async => OrderBookResponseModel(
        orders: [_item(orderId: 'ORD-D1', symbol: 'TCS')],
        brokerConnected: true,
        status: 'OK',
        providerHealth: 'DEGRADED',
        message: 'Fallback latency elevated',
      ),
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(find.text('Provider degraded: Fallback latency elevated'), findsOneWidget);
    expect(find.text('TCS'), findsOneWidget);
  });

  testWidgets('8. Retry transitions back to loading and refetches once', (
    tester,
  ) async {
    final completer = Completer<OrderBookResponseModel>();
    var first = true;
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () {
        if (first) {
          first = false;
          return Future.error(Exception('Network error'));
        }
        return completer.future;
      },
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(repo.orderBookCalls, 1);
    await tester.tap(find.text('Retry Connection'));
    await tester.pump();
    expect(find.byType(CircularProgressIndicator), findsOneWidget);
    expect(repo.orderBookCalls, 2);

    completer.complete(
      OrderBookResponseModel(
        orders: [_item(orderId: 'ORD-R1', symbol: 'INFY')],
        brokerConnected: true,
        status: 'OK',
        providerHealth: 'HEALTHY',
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('INFY'), findsOneWidget);
  });

  testWidgets('9 & 10. Deduplicates by order_id while preserving same-symbol distinct orders', (
    tester,
  ) async {
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () async => OrderBookResponseModel(
        orders: [
          _item(orderId: 'ORD-DUP', symbol: 'SBIN', status: 'OPEN', timestamp: '2026-12-02 10:00:00', pendingQty: 10),
          _item(orderId: 'ORD-DUP', symbol: 'SBIN', status: 'PARTIALLY_FILLED', timestamp: '2026-12-02 10:05:00', filledQty: 4, pendingQty: 6),
          _item(orderId: 'ORD-2', symbol: 'SBIN', status: 'OPEN', timestamp: '2026-12-02 10:06:00', pendingQty: 5),
        ],
        brokerConnected: true,
        status: 'OK',
        providerHealth: 'HEALTHY',
      ),
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(find.text('SBIN'), findsNWidgets(2));
    expect(find.text('PARTIALLY_FILLED'), findsOneWidget);
  });

  testWidgets('11 & 12. Partially filled/terminal filtering and independent Trade Book', (
    tester,
  ) async {
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () async => OrderBookResponseModel(
        orders: [
          _item(orderId: 'O-PF', symbol: 'HDFCBANK', status: 'PARTIALLY_FILLED'),
          _item(orderId: 'O-CMP', symbol: 'ICICIBANK', status: 'COMPLETE'),
          _item(orderId: 'O-CAN', symbol: 'AXISBANK', status: 'CANCELLED'),
          _item(orderId: 'O-REJ', symbol: 'KOTAKBANK', status: 'REJECTED'),
        ],
        brokerConnected: true,
        status: 'OK',
        providerHealth: 'HEALTHY',
      ),
      onFetchTradeBook: () async => TradeBookResponseModel(
        trades: [
          TradeBookItemModel(
            tradeNo: 'TRD-1',
            orderNo: 'O-CMP',
            symbol: 'ICICIBANK',
            txnType: 'BUY',
            quantity: 5,
            tradePrice: 1200.0,
            tradeTime: '10:15:00',
          ),
        ],
        brokerConnected: true,
        status: 'OK',
        providerHealth: 'HEALTHY',
      ),
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(find.text('HDFCBANK'), findsOneWidget);
    await tester.tap(find.text('Completed Orders'));
    await tester.pumpAndSettle();
    expect(find.text('ICICIBANK'), findsOneWidget);

    await tester.ensureVisible(find.text('Trade Book'));
    await tester.tap(find.text('Trade Book'));
    await tester.pumpAndSettle();
    expect(find.text('Qty: 5 • Trade No: TRD-1 • Order No: O-CMP'), findsOneWidget);
  });

  testWidgets('13 & 14. No Paper/Mock fallback on auth failure & display-only', (
    tester,
  ) async {
    final repo = _MockOrderRepository(
      onFetchOrderBookWithStatus: () async => const OrderBookResponseModel(
        orders: [],
        brokerConnected: false,
        status: 'BROKER_AUTH_ERROR',
        message: 'Paytm session token expired (HTTP 401).',
      ),
    );
    await tester.pumpWidget(MaterialApp(home: OrderBookScreen(repository: repo)));
    await tester.pumpAndSettle();

    expect(find.text('Paytm session token expired (HTTP 401)'), findsOneWidget);
    expect(find.byType(Card), findsNothing);
    expect(find.text('Cancel'), findsNothing);
  });
}
