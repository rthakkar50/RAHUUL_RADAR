import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/repositories/live_holdings_repository.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:mobile/data/repositories/scanner_repository.dart';
import 'package:mobile/presentation/screens/scanner/scanner_screen.dart';

String _scannerJson(List<Map<String, dynamic>> results) => jsonEncode({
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

Map<String, dynamic> _scanItem(String symbol) => {
  'Symbol': symbol,
  'Company': symbol,
  'Sector': 'IT',
  'Price': 1500.0,
  'Signal': 'BUY',
  'Score': 85.0,
  'Raw Score': 85.0,
  'Confidence': 80.0,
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

  LiveHoldingsRepository makeHoldingsRepo({VoidCallback? onCall}) =>
      LiveHoldingsRepository(
        client: MockClient((_) async {
          onCall?.call();
          return http.Response(
            jsonEncode({
              'holdings': [
                {
                  'symbol': 'INFY',
                  'exchange': 'NSE',
                  'qty': 10,
                  'avg_price': 1400.0,
                  'ltp': 1450.0,
                  'total_pnl': 500.0,
                },
              ],
              'broker_connected': true,
              'active_broker': 'paytm',
              'status': 'OK',
              'source': 'LIVE_BROKER',
              'provider_health': 'HEALTHY',
            }),
            200,
          );
        }),
      );

  OrderRepository makeOrderRepo({VoidCallback? onCall}) => OrderRepository(
    client: MockClient((_) async {
      onCall?.call();
      return http.Response(
        jsonEncode({
          'orders': [
            {
              'order_id': 'ORD-1',
              'symbol': 'ZOMATO.NS',
              'action': 'BUY',
              'quantity': 5,
              'order_type': 'LIMIT',
              'price': 250.0,
              'trigger_price': 0.0,
              'status': 'OPEN',
              'timestamp': '2026-12-01T10:00:00',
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

  group('MOBILE-SCANNER-05I — Independent-Tab Error Isolation', () {
    testWidgets(
      'Swing HTTP 500 shows Connection Notice in Swing tab without blocking Watchlist or Intraday',
      (WidgetTester tester) async {
        var swingCalls = 0;
        var holdingsCalls = 0;
        var orderCalls = 0;
        var failSwing = true;

        final scannerRepo = ScannerRepository(
          healthChecker: () async => true,
          httpClient: MockClient((req) async {
            if (req.url.path.endsWith('/scanner/intraday')) {
              return http.Response(
                _scannerJson([_scanItem('RELIANCE.NS')]),
                200,
              );
            }
            swingCalls++;
            if (failSwing) {
              return http.Response('{"detail":"Swing 500"}', 500);
            }
            return http.Response(_scannerJson([_scanItem('TCS.NS')]), 200);
          }),
        );

        await tester.pumpWidget(
          MaterialApp(
            home: ScannerScreen(
              repository: scannerRepo,
              orderRepository: makeOrderRepo(onCall: () => orderCalls++),
              liveHoldingsRepository: makeHoldingsRepo(
                onCall: () => holdingsCalls++,
              ),
            ),
          ),
        );
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 50));

        // 1. Swing tab shows Connection Notice & Retry Connection, while TabBarView remains present
        expect(find.byType(TabBarView), findsOneWidget);
        expect(find.text('Connection Notice'), findsOneWidget);
        expect(find.text('Retry Connection'), findsOneWidget);
        expect(swingCalls, equals(1));

        // 2. Retry Connection retries Swing request cleanly
        failSwing = false;
        await tester.ensureVisible(find.text('Retry Connection'));
        await tester.pump();
        await tester.tap(find.text('Retry Connection'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 50));
        expect(swingCalls, equals(2));
        expect(find.text('TCS.NS'), findsOneWidget);

        // 3. Intraday tab works independently
        await tester.tap(find.text('Intraday Scanner'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));
        expect(find.text('RELIANCE.NS'), findsOneWidget);

        // 4. Watchlist tab remains accessible and loads independently
        await tester.ensureVisible(find.text('Watchlist'));
        await tester.pump();
        await tester.tap(find.text('Watchlist'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));

        expect(holdingsCalls, equals(1));
        expect(orderCalls, equals(1));
        expect(find.text('LIVE HOLDINGS'), findsOneWidget);
        expect(find.text('INFY'), findsOneWidget);
        expect(
          find.text('PENDING ORDERS', skipOffstage: false),
          findsOneWidget,
        );
        expect(find.text('ZOMATO.NS', skipOffstage: false), findsOneWidget);

        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump();
      },
    );

    testWidgets(
      'Intraday HTTP 500 isolates error to Intraday tab while Swing and Watchlist remain usable',
      (WidgetTester tester) async {
        final scannerRepo = ScannerRepository(
          healthChecker: () async => true,
          httpClient: MockClient((req) async {
            if (req.url.path.endsWith('/scanner/intraday')) {
              return http.Response('{"detail":"Intraday 500"}', 500);
            }
            return http.Response(_scannerJson([_scanItem('TCS.NS')]), 200);
          }),
        );

        await tester.pumpWidget(
          MaterialApp(
            home: ScannerScreen(
              repository: scannerRepo,
              orderRepository: makeOrderRepo(),
              liveHoldingsRepository: makeHoldingsRepo(),
            ),
          ),
        );
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 50));

        // Swing is populated
        expect(find.text('TCS.NS'), findsOneWidget);

        // Intraday shows its own Connection Notice
        await tester.tap(find.text('Intraday Scanner'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));
        expect(find.text('Connection Notice'), findsOneWidget);
        expect(find.text('Retry Connection'), findsOneWidget);

        // Watchlist remains accessible and renders Live Holdings & Pending Orders
        await tester.ensureVisible(find.text('Watchlist'));
        await tester.pump();
        await tester.tap(find.text('Watchlist'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));
        expect(find.text('LIVE HOLDINGS'), findsOneWidget);
        expect(find.text('INFY'), findsOneWidget);
        expect(find.text('PENDING ORDERS'), findsOneWidget);

        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump();
      },
    );

    testWidgets(
      'Watchlist loads independently even when both Swing and Intraday fail with HTTP 500',
      (WidgetTester tester) async {
        var holdingsCalls = 0;
        var orderCalls = 0;
        final scannerRepo = ScannerRepository(
          healthChecker: () async => true,
          httpClient: MockClient(
            (_) async => http.Response('{"detail":"500"}', 500),
          ),
        );

        await tester.pumpWidget(
          MaterialApp(
            home: ScannerScreen(
              repository: scannerRepo,
              orderRepository: makeOrderRepo(onCall: () => orderCalls++),
              liveHoldingsRepository: makeHoldingsRepo(
                onCall: () => holdingsCalls++,
              ),
            ),
          ),
        );
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 50));

        expect(find.text('Connection Notice'), findsOneWidget);

        await tester.ensureVisible(find.text('Watchlist'));
        await tester.pump();
        await tester.tap(find.text('Watchlist'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));

        expect(holdingsCalls, equals(1));
        expect(orderCalls, equals(1));
        expect(find.text('LIVE HOLDINGS'), findsOneWidget);
        expect(find.text('INFY'), findsOneWidget);
        expect(
          find.text('PENDING ORDERS', skipOffstage: false),
          findsOneWidget,
        );
        expect(find.text('ZOMATO.NS', skipOffstage: false), findsOneWidget);

        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump();
      },
    );
  });
}
