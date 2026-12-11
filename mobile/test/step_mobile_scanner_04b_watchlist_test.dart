import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/models/order_model.dart';
import 'package:mobile/data/repositories/live_holdings_repository.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:mobile/data/repositories/scanner_repository.dart';
import 'package:mobile/presentation/screens/scanner/scanner_screen.dart';

OrderBookItemModel _makeOrder({
  required String orderId,
  required String symbol,
  String action = 'BUY',
  int quantity = 10,
  String orderType = 'LIMIT',
  double price = 1500.0,
  double triggerPrice = 0.0,
  required String status,
  int? filledQty,
  int? pendingQty,
}) {
  return OrderBookItemModel(
    orderId: orderId,
    symbol: symbol,
    action: action,
    quantity: quantity,
    orderType: orderType,
    price: price,
    triggerPrice: triggerPrice,
    status: status,
    timestamp: '2026-12-01T10:15:00',
    filledQty: filledQty,
    pendingQty: pendingQty,
  );
}

String _scannerJson({List<Map<String, dynamic>> results = const []}) {
  return jsonEncode({
    'status': 'COMPLETED',
    'total_universe': 200,
    'total_scanned': 200,
    'qualified_count': results.length,
    'filter_rejected_count': 0,
    'no_data_count': 0,
    'rejected_count': 0,
    'wait_count': 0,
    'error_count': 0,
    'buy_count': results.length,
    'sell_count': 0,
    'watch_count': 0,
    'market_quality': 'HIGH',
    'exec_time': 0.5,
    'scan_timestamp': 1700000000.0,
    'cache_timestamp': 1700000000.0,
    'is_stale': false,
    'cache_age_seconds': 5.0,
    'provider': 'Yahoo Finance',
    'provider_health': 'HEALTHY',
    'fallback_used': false,
    'paytm_authenticated': true,
    'market_status': 'OPEN',
    'qualified_results': results,
  });
}

Map<String, dynamic> _scanItemJson(String symbol) => {
  'Symbol': symbol,
  'Company': symbol,
  'Sector': 'IT',
  'Price': 1500.0,
  'Signal': 'BUY',
  'Score': 84.0,
  'Raw Score': 84.0,
  'Confidence': 78.0,
  'Trend': 'BULLISH',
  'Volume': '1.5M',
  'Risk Reward': '1:2.5',
  'RS Score': 75.0,
  'Entry': 1500.0,
  'Stop Loss': 1450.0,
  'Target 1': 1600.0,
  'Target 2': 1650.0,
  'Target 3': 1700.0,
  'Trade Grade': 'A',
  'Risk Grade': 'LOW',
  'Timestamp': 'LIVE',
};

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('MOBILE-SCANNER-04B — Pending-Order Classification & Safety Gate', () {
    test(
      'Includes OPEN, PENDING, TRIGGER_PENDING, and PARTIALLY_FILLED with pendingQty > 0 only',
      () {
        final response = OrderBookResponseModel(
          brokerConnected: true,
          status: 'OK',
          providerHealth: 'HEALTHY',
          orders: [
            _makeOrder(
              orderId: 'O1',
              symbol: 'INFY.NS',
              status: 'OPEN',
              pendingQty: 10,
            ),
            _makeOrder(
              orderId: 'O2',
              symbol: 'TCS.NS',
              status: 'PENDING',
              pendingQty: 5,
            ),
            _makeOrder(
              orderId: 'O3',
              symbol: 'SBIN.NS',
              status: 'TRIGGER_PENDING',
              pendingQty: 8,
            ),
            _makeOrder(
              orderId: 'O4',
              symbol: 'HDFCBANK.NS',
              status: 'PARTIALLY_FILLED',
              quantity: 10,
              filledQty: 4,
              pendingQty: 6,
            ),
            _makeOrder(
              orderId: 'O5',
              symbol: 'ICICIBANK.NS',
              status: 'PARTIALLY_FILLED',
              quantity: 10,
              filledQty: 10,
              pendingQty: 0,
            ),
            _makeOrder(
              orderId: 'O6',
              symbol: 'AXISBANK.NS',
              status: 'PARTIALLY_FILLED',
              quantity: 10,
              filledQty: 5,
              pendingQty: null,
            ),
            _makeOrder(orderId: 'O7', symbol: 'LT.NS', status: 'COMPLETE'),
            _makeOrder(orderId: 'O8', symbol: 'WIPRO.NS', status: 'COMPLETED'),
            _makeOrder(orderId: 'O9', symbol: 'ITC.NS', status: 'EXECUTED'),
            _makeOrder(
              orderId: 'O10',
              symbol: 'MARUTI.NS',
              status: 'CANCELLED',
            ),
            _makeOrder(orderId: 'O11', symbol: 'TITAN.NS', status: 'REJECTED'),
            _makeOrder(
              orderId: 'O12',
              symbol: 'BAJFINANCE.NS',
              status: 'UNKNOWN',
            ),
            _makeOrder(
              orderId: 'O13',
              symbol: 'HCLTECH.NS',
              status: 'CUSTOM_HOLD',
            ),
          ],
        );

        final qualifying = ScannerScreen.extractQualifyingPendingOrders(
          response,
        );
        expect(
          qualifying.map((o) => o.orderId).toList(),
          equals(['O1', 'O2', 'O3', 'O4']),
        );
      },
    );

    test(
      'Rejects all orders when broker is disconnected, degraded, or unknown',
      () {
        final orders = [
          _makeOrder(
            orderId: 'O1',
            symbol: 'INFY.NS',
            status: 'OPEN',
            pendingQty: 5,
          ),
        ];

        expect(
          ScannerScreen.extractQualifyingPendingOrders(
            OrderBookResponseModel(
              orders: orders,
              brokerConnected: false,
              status: 'BROKER_UNCONFIGURED',
            ),
          ),
          isEmpty,
        );
        expect(
          ScannerScreen.extractQualifyingPendingOrders(
            OrderBookResponseModel(
              orders: orders,
              brokerConnected: false,
              status: 'BROKER_AUTH_ERROR',
            ),
          ),
          isEmpty,
        );
        expect(
          ScannerScreen.extractQualifyingPendingOrders(
            OrderBookResponseModel(
              orders: orders,
              brokerConnected: true,
              status: 'OK',
              providerHealth: 'DEGRADED',
            ),
          ),
          isEmpty,
        );
        expect(
          ScannerScreen.extractQualifyingPendingOrders(
            OrderBookResponseModel(
              orders: orders,
              brokerConnected: null,
              status: 'OK',
            ),
          ),
          isEmpty,
        );
      },
    );

    test(
      'Deduplicates duplicate orderId payloads while preserving multiple distinct orders for one symbol',
      () {
        final response = OrderBookResponseModel(
          brokerConnected: true,
          status: 'OK',
          providerHealth: 'HEALTHY',
          orders: [
            _makeOrder(
              orderId: 'ORD-1',
              symbol: 'NSE:RELIANCE',
              action: 'BUY',
              status: 'OPEN',
              pendingQty: 5,
            ),
            _makeOrder(
              orderId: 'ORD-1',
              symbol: 'NSE:RELIANCE',
              action: 'BUY',
              status: 'OPEN',
              pendingQty: 5,
            ),
            _makeOrder(
              orderId: 'ORD-2',
              symbol: 'RELIANCE.NS',
              action: 'SELL',
              status: 'PENDING',
              pendingQty: 3,
            ),
          ],
        );

        final qualifying = ScannerScreen.extractQualifyingPendingOrders(
          response,
        );
        expect(
          qualifying.map((o) => o.orderId).toList(),
          equals(['ORD-1', 'ORD-2']),
        );

        final groups = ScannerScreen.groupPendingOrdersBySymbol(qualifying);
        expect(groups.length, equals(1));
        expect(groups.first.groupKey, equals('NSE:RELIANCE'));
        expect(groups.first.orders.length, equals(2));
      },
    );
  });

  group('MOBILE-SCANNER-04B — Exchange-Aware Symbol Safety', () {
    test(
      'Matches same-exchange symbols and blocks NSE vs BSE collisions when both are known',
      () {
        expect(
          ScannerScreen.symbolsMatch('NSE:RELIANCE', 'RELIANCE.NS'),
          isTrue,
        );
        expect(
          ScannerScreen.symbolsMatch('BSE:RELIANCE', 'RELIANCE.BO'),
          isTrue,
        );
        expect(
          ScannerScreen.symbolsMatch('NSE:RELIANCE', 'BSE:RELIANCE'),
          isFalse,
        );
        expect(
          ScannerScreen.symbolsMatch('RELIANCE.NS', 'RELIANCE.BO'),
          isFalse,
        );
        expect(ScannerScreen.symbolsMatch('RELIANCE', 'RELIANCE.NS'), isTrue);
        expect(
          ScannerScreen.matchesPendingSymbolSet('RELIANCE.BO', {
            'NSE:RELIANCE',
          }),
          isFalse,
        );
        expect(
          ScannerScreen.matchesPendingSymbolSet('RELIANCE.NS', {
            'NSE:RELIANCE',
          }),
          isTrue,
        );
      },
    );
  });

  group('MOBILE-SCANNER-04B — Watchlist Widget States & Pull-to-Refresh', () {
    ScannerRepository makeScannerRepo({
      List<Map<String, dynamic>> swingResults = const [],
    }) {
      return ScannerRepository(
        healthChecker: () async => true,
        httpClient: MockClient((req) async {
          if (req.url.path.endsWith('/scanner/intraday')) {
            return http.Response(_scannerJson(), 200);
          }
          return http.Response(_scannerJson(results: swingResults), 200);
        }),
      );
    }

    LiveHoldingsRepository makeEmptyHoldingsRepo() => LiveHoldingsRepository(
      client: MockClient(
        (_) async => http.Response(
          jsonEncode({
            'holdings': [],
            'broker_connected': true,
            'active_broker': 'paytm',
            'status': 'OK',
            'source': 'LIVE_BROKER',
            'provider_health': 'HEALTHY',
          }),
          200,
        ),
      ),
    );

    testWidgets(
      'Connected with pending orders renders outside-scanner orders, grouped orders, holdings disclosure, and Swing badge',
      (WidgetTester tester) async {
        var orderCalls = 0;
        final orderRepo = OrderRepository(
          client: MockClient((req) async {
            orderCalls++;
            return http.Response(
              jsonEncode({
                'orders': [
                  {
                    'order_id': 'ORD-101',
                    'symbol': 'ZOMATO.NS',
                    'action': 'BUY',
                    'quantity': 20,
                    'order_type': 'LIMIT',
                    'price': 250.0,
                    'trigger_price': 0.0,
                    'status': 'OPEN',
                    'timestamp': '2026-12-01T10:00:00',
                    'pending_qty': 20,
                  },
                  {
                    'order_id': 'ORD-102',
                    'symbol': 'NSE:ZOMATO',
                    'action': 'SELL',
                    'quantity': 10,
                    'order_type': 'SL',
                    'price': 270.0,
                    'trigger_price': 268.0,
                    'status': 'PARTIALLY_FILLED',
                    'timestamp': '2026-12-01T10:05:00',
                    'filled_qty': 4,
                    'pending_qty': 6,
                  },
                  {
                    'order_id': 'ORD-103',
                    'symbol': 'TCS.NS',
                    'action': 'BUY',
                    'quantity': 5,
                    'order_type': 'LIMIT',
                    'price': 3900.0,
                    'trigger_price': 0.0,
                    'status': 'PENDING',
                    'timestamp': '2026-12-01T10:06:00',
                    'pending_qty': 5,
                  },
                ],
                'broker_connected': true,
                'status': 'OK',
                'provider_health': 'HEALTHY',
              }),
              200,
            );
          }),
        );

        await tester.pumpWidget(
          MaterialApp(
            home: ScannerScreen(
              repository: makeScannerRepo(
                swingResults: [_scanItemJson('TCS.NS')],
              ),
              orderRepository: orderRepo,
              liveHoldingsRepository: makeEmptyHoldingsRepo(),
            ),
          ),
        );
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 50));

        expect(orderCalls, equals(0));

        // Enter Watchlist tab -> triggers single fetchOrderBookWithStatus() call
        await tester.ensureVisible(find.text('Watchlist'));
        await tester.pump();
        await tester.ensureVisible(find.text('Watchlist'));
        await tester.pump();
        await tester.tap(find.text('Watchlist'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));

        expect(orderCalls, equals(1));
        expect(find.text('LIVE HOLDINGS'), findsOneWidget);
        expect(find.text('PENDING ORDERS'), findsOneWidget);
        // ZOMATO.NS is outside Swing/Intraday scanner results yet renders in Watchlist
        expect(find.text('ZOMATO.NS', skipOffstage: false), findsOneWidget);
        expect(find.text('2 orders', skipOffstage: false), findsOneWidget);
        expect(
          find.text('PENDING ORDER', skipOffstage: false),
          findsAtLeastNWidgets(1),
        );
        expect(find.text('TCS.NS', skipOffstage: false), findsOneWidget);
        // Ensure mock PaytmBrokerAdapter holdings are NOT shown
        expect(find.text('TVSMOTOR.NS'), findsNothing);

        // Pull-to-refresh invokes fetchOrderBookWithStatus() again
        await tester.fling(
          find.descendant(
            of: find.byType(RefreshIndicator),
            matching: find.byType(ListView),
          ),
          const Offset(0, 300),
          1000,
        );
        await tester.pump();
        await tester.pump(const Duration(seconds: 1));
        await tester.pump(const Duration(seconds: 1));
        expect(orderCalls, equals(2));

        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump();
      },
    );

    testWidgets(
      'Connected empty, BROKER_UNCONFIGURED, BROKER_AUTH_ERROR, BROKER_ERROR, and network error with Retry are distinct',
      (WidgetTester tester) async {
        late http.Response Function(http.Request) handler;
        final orderRepo = OrderRepository(
          client: MockClient((req) async => handler(req)),
        );

        // 1. Connected empty
        handler = (_) => http.Response(
          jsonEncode({
            'orders': [],
            'broker_connected': true,
            'status': 'OK',
            'provider_health': 'HEALTHY',
          }),
          200,
        );

        await tester.pumpWidget(
          MaterialApp(
            home: ScannerScreen(
              repository: makeScannerRepo(),
              orderRepository: orderRepo,
              liveHoldingsRepository: makeEmptyHoldingsRepo(),
            ),
          ),
        );
        await tester.pump();
        await tester.ensureVisible(find.text('Watchlist'));
        await tester.pump();
        await tester.tap(find.text('Watchlist'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));

        expect(find.text('No active pending orders.'), findsOneWidget);
        expect(
          find.text('No Live Broker pending orders were found.'),
          findsOneWidget,
        );

        // 2. BROKER_UNCONFIGURED on refresh
        handler = (_) => http.Response(
          jsonEncode({
            'orders': [],
            'broker_connected': false,
            'status': 'BROKER_UNCONFIGURED',
            'message': 'Credentials missing',
            'provider_health': 'DEGRADED',
          }),
          200,
        );
        await tester.tap(find.byIcon(Icons.refresh));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 100));
        expect(find.text('Broker Not Configured'), findsOneWidget);

        // 3. BROKER_AUTH_ERROR on Retry
        handler = (_) => http.Response(
          jsonEncode({
            'orders': [],
            'broker_connected': false,
            'status': 'BROKER_AUTH_ERROR',
            'message': 'Session expired',
            'provider_health': 'DEGRADED',
          }),
          200,
        );
        await tester.ensureVisible(find.text('Retry'));
        await tester.pump();
        await tester.tap(find.text('Retry'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 100));
        expect(find.text('Authentication Required'), findsOneWidget);

        // 4. BROKER_ERROR / DEGRADED on Retry
        handler = (_) => http.Response(
          jsonEncode({
            'orders': [],
            'broker_connected': false,
            'status': 'BROKER_ERROR',
            'message': 'Gateway down',
            'provider_health': 'DEGRADED',
          }),
          200,
        );
        await tester.ensureVisible(find.text('Retry'));
        await tester.pump();
        await tester.tap(find.text('Retry'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 100));
        expect(find.text('Broker / Provider Unavailable'), findsOneWidget);

        // 5. Network / HTTP failure shows Retry
        handler = (_) => http.Response('{"detail":"error"}', 503);
        await tester.ensureVisible(find.text('Retry'));
        await tester.pump();
        await tester.tap(find.text('Retry'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 100));
        expect(find.text('Unable to Load Pending Orders'), findsOneWidget);
        expect(find.text('Retry'), findsOneWidget);

        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump();
      },
    );
  });
}
