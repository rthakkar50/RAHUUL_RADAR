import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/network/api_config.dart';
import 'package:mobile/data/models/live_holdings_model.dart';
import 'package:mobile/data/repositories/live_holdings_repository.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:mobile/data/repositories/scanner_repository.dart';
import 'package:mobile/presentation/screens/scanner/scanner_screen.dart';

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

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('MOBILE-SCANNER-05C — LiveHoldingsModel & Repository', () {
    test(
      'Parses verified Paytm Live Holdings response and preserves exchange only when provided',
      () async {
        final repo = LiveHoldingsRepository(
          client: MockClient((req) async {
            expect(
              req.url.toString(),
              equals('${ApiConfig.baseUrl}/brokers/holdings'),
            );
            return http.Response(
              jsonEncode({
                'holdings': [
                  {
                    'symbol': 'RELIANCE',
                    'exchange': 'bse',
                    'qty': 10,
                    'avg_price': 2400.0,
                    'ltp': 2500.0,
                    'realized_pnl': 0.0,
                    'unrealized_pnl': 1000.0,
                    'total_pnl': 1000.0,
                  },
                  {
                    'symbol': 'TCS',
                    'qty': 5,
                    'avg_price': 3800.0,
                    'ltp': 3900.0,
                  },
                ],
                'broker_connected': true,
                'active_broker': 'paytm',
                'status': 'OK',
                'source': 'LIVE_BROKER',
                'provider_health': 'HEALTHY',
                'timestamp': 1700000000.0,
              }),
              200,
            );
          }),
        );

        final res = await repo.fetchLiveHoldings();
        expect(res.isVerifiedLive, isTrue);
        expect(res.activeBroker, equals('paytm'));
        expect(res.holdings.length, equals(2));
        expect(res.holdings[0].symbol, equals('RELIANCE'));
        expect(res.holdings[0].exchange, equals('BSE'));
        expect(res.holdings[0].totalPnl, equals(1000.0));
        expect(res.holdings[1].symbol, equals('TCS'));
        expect(res.holdings[1].exchange, isNull);
        expect(res.holdings[1].totalPnl, isNull);
      },
    );

    test(
      'Gate fails closed unless broker_connected==true, status==OK, source==LIVE_BROKER, and providerHealth==HEALTHY',
      () {
        for (final validHealth in ['HEALTHY', 'healthy', ' Healthy ']) {
          expect(
            LiveHoldingsResponseModel.fromJson({
              'holdings': [],
              'broker_connected': true,
              'status': 'OK',
              'source': 'LIVE_BROKER',
              'provider_health': validHealth,
            }).isVerifiedLive,
            isTrue,
          );
        }

        // Direct constructor normalization check
        expect(
          const LiveHoldingsResponseModel(
            holdings: [],
            brokerConnected: true,
            status: 'OK',
            source: 'LIVE_BROKER',
            providerHealth: ' healthy ',
          ).isVerifiedLive,
          isTrue,
        );

        for (final payload in [
          // Missing, null, empty, whitespace, degraded, unknown provider_health
          {
            'holdings': [],
            'broker_connected': true,
            'status': 'OK',
            'source': 'LIVE_BROKER',
          },
          {
            'holdings': [],
            'broker_connected': true,
            'status': 'OK',
            'source': 'LIVE_BROKER',
            'provider_health': null,
          },
          {
            'holdings': [],
            'broker_connected': true,
            'status': 'OK',
            'source': 'LIVE_BROKER',
            'provider_health': '',
          },
          {
            'holdings': [],
            'broker_connected': true,
            'status': 'OK',
            'source': 'LIVE_BROKER',
            'provider_health': '   ',
          },
          {
            'holdings': [],
            'broker_connected': true,
            'status': 'OK',
            'source': 'LIVE_BROKER',
            'provider_health': 'DEGRADED',
          },
          {
            'holdings': [],
            'broker_connected': true,
            'status': 'OK',
            'source': 'LIVE_BROKER',
            'provider_health': 'UNKNOWN',
          },
          // Missing or false broker_connected
          {
            'holdings': [],
            'status': 'OK',
            'source': 'LIVE_BROKER',
            'provider_health': 'HEALTHY',
          },
          {
            'holdings': [],
            'broker_connected': false,
            'status': 'OK',
            'source': 'LIVE_BROKER',
            'provider_health': 'HEALTHY',
          },
          // Non-OK status
          {
            'holdings': [],
            'broker_connected': false,
            'status': 'BROKER_UNCONFIGURED',
            'provider_health': 'HEALTHY',
          },
          {
            'holdings': [],
            'broker_connected': false,
            'status': 'BROKER_UNSUPPORTED',
            'provider_health': 'HEALTHY',
          },
          {
            'holdings': [],
            'broker_connected': false,
            'status': 'BROKER_AUTH_ERROR',
            'provider_health': 'HEALTHY',
          },
          {
            'holdings': [],
            'broker_connected': false,
            'status': 'BROKER_ERROR',
            'provider_health': 'DEGRADED',
          },
          // Non-LIVE_BROKER source
          {
            'holdings': [],
            'broker_connected': true,
            'status': 'OK',
            'source': 'PAPER_TRADING',
            'provider_health': 'HEALTHY',
          },
          {
            'holdings': [],
            'broker_connected': true,
            'status': 'OK',
            'provider_health': 'HEALTHY',
          },
        ]) {
          final model = LiveHoldingsResponseModel.fromJson(payload);
          expect(model.isVerifiedLive, isFalse);
          expect(ScannerScreen.extractVerifiedLiveHoldings(model), isEmpty);
        }
      },
    );

    test(
      'Rejects malformed holdings fields, HTTP 404, and network errors',
      () async {
        expect(
          () => LiveHoldingsResponseModel.fromJson({'holdings': 'bad'}),
          throwsFormatException,
        );
        expect(
          () => LiveHoldingsResponseModel.fromJson({
            'holdings': [
              {
                'symbol': 'INFY',
                'qty': 'bad',
                'avg_price': 100.0,
                'ltp': 100.0,
              },
            ],
          }),
          throwsFormatException,
        );

        final repo404 = LiveHoldingsRepository(
          client: MockClient((_) async => http.Response('Not Found', 404)),
        );
        await expectLater(repo404.fetchLiveHoldings(), throwsException);

        final repoNet = LiveHoldingsRepository(
          client: MockClient((_) async => throw Exception('SocketException')),
        );
        await expectLater(repoNet.fetchLiveHoldings(), throwsException);
      },
    );

    test('Exchange-aware matching prevents NSE vs BSE holding collisions', () {
      const nseHolding = LiveHoldingItemModel(
        symbol: 'RELIANCE',
        exchange: 'NSE',
        qty: 10,
        avgPrice: 2400.0,
        ltp: 2500.0,
      );
      final key = ScannerScreen.holdingIdentityKey(nseHolding);
      expect(key, equals('NSE:RELIANCE'));
      expect(
        ScannerScreen.matchesPendingSymbolSet('RELIANCE.NS', {key}),
        isTrue,
      );
      expect(
        ScannerScreen.matchesPendingSymbolSet('RELIANCE.BO', {key}),
        isFalse,
      );
    });
  });

  group(
    'MOBILE-SCANNER-05C — Watchlist Live Holdings & Pending Orders Isolation',
    () {
      ScannerRepository makeScannerRepo() => ScannerRepository(
        healthChecker: () async => true,
        httpClient: MockClient(
          (req) async => http.Response(_scannerJson(), 200),
        ),
      );

      testWidgets(
        'Renders separate LIVE HOLDINGS and PENDING ORDERS sections and isolates failures',
        (WidgetTester tester) async {
          var holdingsCalls = 0;
          var ordersCalls = 0;
          late http.Response Function(http.Request) holdingsHandler;
          late http.Response Function(http.Request) ordersHandler;

          holdingsHandler = (_) => http.Response(
            jsonEncode({
              'holdings': [
                {
                  'symbol': 'INFY',
                  'exchange': 'NSE',
                  'qty': 12,
                  'avg_price': 1400.0,
                  'ltp': 1450.0,
                  'total_pnl': 600.0,
                },
                {'symbol': 'SBIN', 'qty': 20, 'avg_price': 750.0, 'ltp': 760.0},
              ],
              'broker_connected': true,
              'active_broker': 'paytm',
              'status': 'OK',
              'source': 'LIVE_BROKER',
              'provider_health': 'HEALTHY',
            }),
            200,
          );

          ordersHandler = (_) => http.Response(
            jsonEncode({
              'orders': [
                {
                  'order_id': 'ORD-201',
                  'symbol': 'ZOMATO.NS',
                  'action': 'BUY',
                  'quantity': 15,
                  'order_type': 'LIMIT',
                  'price': 250.0,
                  'trigger_price': 0.0,
                  'status': 'OPEN',
                  'timestamp': '2026-12-01T10:00:00',
                  'pending_qty': 15,
                },
              ],
              'broker_connected': true,
              'status': 'OK',
              'provider_health': 'HEALTHY',
            }),
            200,
          );

          final holdingsRepo = LiveHoldingsRepository(
            client: MockClient((req) async {
              holdingsCalls++;
              return holdingsHandler(req);
            }),
          );
          final orderRepo = OrderRepository(
            client: MockClient((req) async {
              ordersCalls++;
              return ordersHandler(req);
            }),
          );

          await tester.pumpWidget(
            MaterialApp(
              home: ScannerScreen(
                repository: makeScannerRepo(),
                orderRepository: orderRepo,
                liveHoldingsRepository: holdingsRepo,
              ),
            ),
          );
          await tester.pump();
          await tester.ensureVisible(find.text('Watchlist'));
          await tester.pump();
          await tester.tap(find.text('Watchlist'));
          await tester.pump();
          await tester.pump(const Duration(milliseconds: 350));

          expect(holdingsCalls, equals(1));
          expect(ordersCalls, equals(1));
          expect(find.text('LIVE HOLDINGS'), findsOneWidget);
          expect(find.text('LIVE_BROKER • PAYTM'), findsOneWidget);
          expect(find.text('INFY'), findsOneWidget);
          expect(find.text('SBIN'), findsOneWidget);
          expect(find.text('PENDING ORDERS'), findsOneWidget);
          expect(find.text('ZOMATO.NS', skipOffstage: false), findsOneWidget);

          // Pending Orders fails on Pull-to-Refresh -> Holdings remains populated!
          ordersHandler = (_) => http.Response('{"detail":"down"}', 503);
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

          expect(holdingsCalls, equals(2));
          expect(ordersCalls, equals(2));
          expect(find.text('INFY'), findsOneWidget);
          expect(
            find.text('Unable to Load Pending Orders', skipOffstage: false),
            findsOneWidget,
          );

          // Holdings becomes BROKER_UNSUPPORTED while Pending Orders recovers -> Pending Orders stays visible!
          holdingsHandler = (_) => http.Response(
            jsonEncode({
              'holdings': [],
              'broker_connected': false,
              'active_broker': 'dhan',
              'status': 'BROKER_UNSUPPORTED',
              'message': 'Dhan unsupported',
              'provider_health': 'DEGRADED',
            }),
            200,
          );
          ordersHandler = (_) => http.Response(
            jsonEncode({
              'orders': [
                {
                  'order_id': 'ORD-201',
                  'symbol': 'ZOMATO.NS',
                  'action': 'BUY',
                  'quantity': 15,
                  'order_type': 'LIMIT',
                  'price': 250.0,
                  'trigger_price': 0.0,
                  'status': 'OPEN',
                  'timestamp': '2026-12-01T10:00:00',
                  'pending_qty': 15,
                },
              ],
              'broker_connected': true,
              'status': 'OK',
              'provider_health': 'HEALTHY',
            }),
            200,
          );

          await tester.tap(find.byIcon(Icons.refresh));
          await tester.pump();
          await tester.pump(const Duration(milliseconds: 100));

          expect(
            find.text('Live Holdings Unsupported for Active Broker'),
            findsOneWidget,
          );
          expect(find.text('ZOMATO.NS', skipOffstage: false), findsOneWidget);

          await tester.pumpWidget(const SizedBox.shrink());
          await tester.pump();
        },
      );

      testWidgets(
        'Connected empty holdings and HTTP 404 holdings show distinct states',
        (WidgetTester tester) async {
          late http.Response Function(http.Request) holdingsHandler;
          holdingsHandler = (_) => http.Response(
            jsonEncode({
              'holdings': [],
              'broker_connected': true,
              'active_broker': 'paytm',
              'status': 'OK',
              'source': 'LIVE_BROKER',
              'provider_health': 'HEALTHY',
            }),
            200,
          );

          final holdingsRepo = LiveHoldingsRepository(
            client: MockClient((req) async => holdingsHandler(req)),
          );
          final orderRepo = OrderRepository(
            client: MockClient(
              (_) async => http.Response(
                jsonEncode({
                  'orders': [],
                  'broker_connected': true,
                  'status': 'OK',
                  'provider_health': 'HEALTHY',
                }),
                200,
              ),
            ),
          );

          await tester.pumpWidget(
            MaterialApp(
              home: ScannerScreen(
                repository: makeScannerRepo(),
                orderRepository: orderRepo,
                liveHoldingsRepository: holdingsRepo,
              ),
            ),
          );
          await tester.pump();
          await tester.ensureVisible(find.text('Watchlist'));
          await tester.pump();
          await tester.tap(find.text('Watchlist'));
          await tester.pump();
          await tester.pump(const Duration(milliseconds: 350));

          expect(find.text('No live holdings.'), findsOneWidget);
          expect(find.text('No active pending orders.'), findsOneWidget);

          holdingsHandler = (_) => http.Response('Not Found', 404);
          await tester.tap(find.byIcon(Icons.refresh));
          await tester.pump();
          await tester.pump(const Duration(milliseconds: 100));

          expect(find.text('Unable to Load Live Holdings'), findsOneWidget);
          expect(find.text('No active pending orders.'), findsOneWidget);

          await tester.pumpWidget(const SizedBox.shrink());
          await tester.pump();
        },
      );
    },
  );
}
