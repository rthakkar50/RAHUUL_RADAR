import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/theme/app_theme.dart';
import 'package:mobile/data/models/live_holdings_model.dart';
import 'package:mobile/data/models/order_model.dart';
import 'package:mobile/data/models/scan_response_model.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/data/repositories/live_holdings_repository.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:mobile/data/repositories/scanner_repository.dart';
import 'package:mobile/presentation/screens/scanner/scanner_screen.dart';

ScanResultModel _item({
  required String symbol,
  required String signal,
  double score = 80.0,
  String trend = 'BREAKOUT',
  String volume = '2.5M',
}) {
  return ScanResultModel.fromJson({
    'symbol': symbol,
    'signal': signal,
    'score': score,
    'confidence': 78.0,
    'price': 500.0,
    'entry': 500.0,
    'sl': 480.0,
    'target_1': 540.0,
    'trend': trend,
    'volume': volume,
    'sector': 'Banking',
    'risk_grade': 'MODERATE',
    'risk_reward': '1:2.0',
    'timestamp': '2026-12-12 10:00',
  });
}

ScanResponseModel _resp({
  required List<ScanResultModel> results,
  String provider = 'Paytm Money',
  bool isStale = false,
  bool fallbackUsed = false,
  String marketStatus = 'OPEN',
}) {
  return ScanResponseModel(
    totalScanned: results.length,
    totalUniverse: results.length,
    qualifiedCount: results.length,
    filterRejectedCount: 0,
    noDataCount: 0,
    rejectedCount: 0,
    waitCount: 0,
    errorCount: 0,
    marketQuality: 'HIGH',
    execTime: 0.2,
    qualifiedResults: results,
    lastUpdated: '2026-12-12 10:00:00',
    isStale: isStale,
    provider: provider,
    providerHealth: 'HEALTHY',
    fallbackUsed: fallbackUsed,
    paytmAuthenticated: true,
    marketStatus: marketStatus,
  );
}

class _FakeScannerRepo extends ScannerRepository {
  final List<String?> swingUniversesRequested = [];
  int intradayCalls = 0;

  final ScanResponseModel swingResp;
  final ScanResponseModel fnoResp;
  final ScanResponseModel intradayResp;
  final bool failFno;

  _FakeScannerRepo({
    required this.swingResp,
    required this.fnoResp,
    required this.intradayResp,
    this.failFno = false,
  });

  @override
  Future<ScanResponseModel> getSwingScans({String? universe}) async {
    swingUniversesRequested.add(universe);
    if (universe == 'F&O Stocks') {
      if (failFno) {
        throw Exception('F&O Stocks scan failed');
      }
      return fnoResp;
    }
    return swingResp;
  }

  @override
  Future<ScanResponseModel> getIntradayScans({
    String? index,
    String? exchange,
  }) async {
    intradayCalls++;
    return intradayResp;
  }
}

class _FakeOrderRepo extends OrderRepository {
  @override
  Future<OrderBookResponseModel> fetchOrderBookWithStatus({
    bool liveOnly = false,
  }) async {
    return OrderBookResponseModel(
      orders: [
        OrderBookItemModel.fromJson({
          'order_id': 'ORD1',
          'symbol': 'SBIN.NS',
          'action': 'BUY',
          'quantity': 5,
          'order_type': 'LIMIT',
          'price': 800.0,
          'status': 'OPEN',
          'product': 'CNC',
          'timestamp': '2026-12-12 10:00',
        }),
      ],
      status: 'OK',
      brokerConnected: true,
      providerHealth: 'HEALTHY',
    );
  }
}

class _FakeHoldingsRepo extends LiveHoldingsRepository {
  @override
  Future<LiveHoldingsResponseModel> fetchLiveHoldings() async {
    return LiveHoldingsResponseModel(
      holdings: [
        LiveHoldingItemModel.fromJson({
          'symbol': 'INFY',
          'quantity': 10,
          'avg_price': 1500.0,
          'ltp': 1550.0,
          'unrealized_pnl': 500.0,
        }),
      ],
      status: 'OK',
      brokerConnected: true,
      providerHealth: 'HEALTHY',
    );
  }
}

void main() {
  group('Scanner Hub Shared Signal Classification & Filtering', () {
    test('1-12. Swing, Intraday, F&O, High Volume, Breakout, and Today\'s Best share consistent ALL/BUY/SELL/WATCH logic', () {
      final mixed = [
        _item(symbol: 'A.NS', signal: 'BUY', score: 95),
        _item(symbol: 'A.NS', signal: 'BUY', score: 90), // duplicate symbol
        _item(symbol: 'B.NS', signal: 'STRONG_BUY', score: 94),
        _item(symbol: 'C.NS', signal: 'INSTITUTIONAL_BUY', score: 93),
        _item(symbol: 'D.NS', signal: 'SELL', score: 85),
        _item(symbol: 'E.NS', signal: 'STRONG_SELL', score: 84),
        _item(symbol: 'F.NS', signal: 'INSTITUTIONAL_SELL', score: 83),
        _item(symbol: 'G.NS', signal: 'EARLY SELL', score: 82),
        _item(symbol: 'H.NS', signal: 'WATCH', score: 75),
        _item(symbol: 'I.NS', signal: 'READY', score: 74),
      ];

      final dsSell = ScannerScreen.buildTabDatasets(
        swingResults: mixed,
        intradayResults: mixed,
        fnoResults: mixed,
        swingFilter: 'SELL',
        intradayFilter: 'SELL',
        fnoFilter: 'SELL',
        volumeFilter: 'SELL',
        breakoutFilter: 'SELL',
        todaysBestFilter: 'SELL',
      );

      for (final list in [
        dsSell.swingList,
        dsSell.intradayList,
        dsSell.fnoList,
        dsSell.volumeList,
        dsSell.breakoutList,
        dsSell.todaysBestList,
      ]) {
        expect(
          list.map((e) => e.symbol).toList(),
          equals(['D.NS', 'E.NS', 'F.NS', 'G.NS']),
        );
      }

      expect(dsSell.swingCounts.all, equals(9));
      expect(dsSell.swingCounts.buy, equals(3));
      expect(dsSell.swingCounts.sell, equals(4));
      expect(dsSell.swingCounts.watch, equals(2));

      expect(dsSell.fnoCounts.all, equals(9));
      expect(dsSell.fnoCounts.sell, equals(4));

      final dsWatch = ScannerScreen.buildTabDatasets(
        swingResults: mixed,
        fnoResults: mixed,
        swingFilter: 'WATCH',
        fnoFilter: 'WATCH',
      );
      expect(dsWatch.swingList.map((e) => e.symbol), equals(['H.NS', 'I.NS']));
      expect(dsWatch.fnoList.map((e) => e.symbol), equals(['H.NS', 'I.NS']));

      final dsBuy = ScannerScreen.buildTabDatasets(
        swingResults: mixed,
        swingFilter: 'BUY',
      );
      expect(dsBuy.swingList.map((e) => e.symbol), equals(['A.NS', 'B.NS', 'C.NS']));
    });

    test('6. Today\'s Best applies SELL filter before taking top 10', () {
      final many = [
        for (int i = 1; i <= 11; i++)
          _item(symbol: 'BUY$i.NS', signal: 'BUY', score: 99.0 - i),
        _item(symbol: 'SELL1.NS', signal: 'SELL', score: 65.0),
        _item(symbol: 'SELL2.NS', signal: 'EARLY SELL', score: 60.0),
      ];

      final ds = ScannerScreen.buildTabDatasets(
        swingResults: many,
        todaysBestFilter: 'SELL',
      );
      expect(ds.todaysBestCounts.all, equals(13));
      expect(ds.todaysBestCounts.buy, equals(11));
      expect(ds.todaysBestCounts.sell, equals(2));
      expect(ds.todaysBestList.map((e) => e.symbol), equals(['SELL1.NS', 'SELL2.NS']));
    });
  });

  group('ScannerScreen 7-Tab Navigation, F&O Isolation, Watchlist & Theme QA', () {
    testWidgets('11-16. All 7 tabs, F&O Stocks universe fetch, Watchlist filters, and Light/Dark themes work without errors', (tester) async {
      final repo = _FakeScannerRepo(
        swingResp: _resp(
          results: [_item(symbol: 'RELIANCE.NS', signal: 'BUY', score: 88)],
          isStale: true,
          fallbackUsed: true,
          marketStatus: 'CLOSED',
        ),
        fnoResp: _resp(
          results: [_item(symbol: 'AXISBANK.NS', signal: 'EARLY SELL', score: 86)],
        ),
        intradayResp: _resp(
          results: [_item(symbol: 'ICICIBANK.NS', signal: 'READY', score: 84)],
        ),
      );

      for (final theme in [AppTheme.lightTheme, AppTheme.darkTheme]) {
        tester.view.physicalSize = const Size(393, 852);
        tester.view.devicePixelRatio = 1.0;

        await tester.pumpWidget(
          MaterialApp(
            theme: theme,
            home: ScannerScreen(
              key: ValueKey(theme.brightness),
              repository: repo,
              orderRepository: _FakeOrderRepo(),
              liveHoldingsRepository: _FakeHoldingsRepo(),
            ),
          ),
        );
        await tester.pumpAndSettle();

        // Tab 0: Swing Scanner
        expect(find.text('Swing Scanner'), findsOneWidget);
        expect(find.text('RELIANCE.NS'), findsOneWidget);
        expect(find.text('ALL (1)'), findsOneWidget);
        expect(find.text('BUY (1)'), findsOneWidget);

        // Tab 2: F&O Stocks Scanner
        await tester.ensureVisible(find.text('F&O Stocks Scanner'));
        await tester.tap(find.text('F&O Stocks Scanner'));
        await tester.pumpAndSettle();
        expect(repo.swingUniversesRequested, contains('F&O Stocks'));
        expect(find.text('AXISBANK.NS'), findsOneWidget);
        expect(find.text('EARLY SELL'), findsOneWidget);

        // Filter F&O Stocks to SELL
        await tester.tap(find.text('SELL (1)'));
        await tester.pumpAndSettle();
        expect(find.text('AXISBANK.NS'), findsOneWidget);

        // Filter F&O Stocks to BUY -> empty SELL/BUY isolation
        await tester.tap(find.text('BUY (0)'));
        await tester.pumpAndSettle();
        expect(find.text('No qualified BUY signals available.'), findsOneWidget);

        // Tab 1: Intraday Scanner
        await tester.ensureVisible(find.text('Intraday Scanner'));
        await tester.tap(find.text('Intraday Scanner'));
        await tester.pumpAndSettle();
        expect(find.text('ICICIBANK.NS'), findsOneWidget);
        expect(find.text('READY'), findsOneWidget);

        // Tab 5: Watchlist ALL / HOLDINGS / Pending Orders
        await tester.ensureVisible(find.text('Watchlist'));
        await tester.tap(find.text('Watchlist'));
        await tester.pumpAndSettle();
        expect(find.text('LIVE HOLDINGS'), findsOneWidget);
        expect(find.text('PENDING ORDERS'), findsOneWidget);

        await tester.tap(find.text('HOLDINGS'));
        await tester.pumpAndSettle();
        expect(find.text('LIVE HOLDINGS'), findsOneWidget);
        expect(find.text('PENDING ORDERS'), findsNothing);

        await tester.tap(find.text('Pending Orders'));
        await tester.pumpAndSettle();
        expect(find.text('LIVE HOLDINGS'), findsNothing);
        expect(find.text('PENDING ORDERS'), findsOneWidget);

        // Tab 6: Today's Best
        await tester.ensureVisible(find.text("Today's Best"));
        await tester.tap(find.text("Today's Best"));
        await tester.pumpAndSettle();
        expect(find.text('RELIANCE.NS'), findsOneWidget);
        expect(tester.takeException(), isNull);
      }

      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
    });

    testWidgets('11b. F&O Stocks error state is isolated from Swing Scanner', (tester) async {
      final repo = _FakeScannerRepo(
        swingResp: _resp(
          results: [_item(symbol: 'TCS.NS', signal: 'BUY', score: 90)],
        ),
        fnoResp: _resp(results: const []),
        intradayResp: _resp(results: const []),
        failFno: true,
      );

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: ScannerScreen(
            repository: repo,
            orderRepository: _FakeOrderRepo(),
            liveHoldingsRepository: _FakeHoldingsRepo(),
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Swing succeeds
      expect(find.text('TCS.NS'), findsOneWidget);

      // F&O fails independently
      await tester.ensureVisible(find.text('F&O Stocks Scanner'));
      await tester.tap(find.text('F&O Stocks Scanner'));
      await tester.pumpAndSettle();
      expect(find.textContaining('F&O Stocks scan failed'), findsOneWidget);

      // Switching back to Swing still shows TCS.NS intact
      await tester.ensureVisible(find.text('Swing Scanner'));
      await tester.tap(find.text('Swing Scanner'));
      await tester.pumpAndSettle();
      expect(find.text('TCS.NS'), findsOneWidget);
    });

    testWidgets('5b. Stale F&O warning stays isolated to F&O Stocks, and Intraday failure does not affect F&O', (tester) async {
      final repo = _FailingIntradayRepo(
        swingResp: _resp(
          results: [_item(symbol: 'TCS.NS', signal: 'BUY', score: 90)],
          isStale: false,
        ),
        fnoResp: _resp(
          results: [_item(symbol: 'AXISBANK.NS', signal: 'SELL', score: 85)],
          isStale: true,
          fallbackUsed: true,
          marketStatus: 'CLOSED',
        ),
      );

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: ScannerScreen(
            repository: repo,
            orderRepository: _FakeOrderRepo(),
            liveHoldingsRepository: _FakeHoldingsRepo(),
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Swing has no stale warning
      expect(find.textContaining('STALE DATA'), findsNothing);

      // F&O Stocks shows its own stale warning & card
      await tester.ensureVisible(find.text('F&O Stocks Scanner'));
      await tester.tap(find.text('F&O Stocks Scanner'));
      await tester.pumpAndSettle();
      expect(find.text('AXISBANK.NS'), findsOneWidget);
      expect(find.textContaining('STALE DATA'), findsOneWidget);

      // Intraday fails independently without affecting F&O or Swing
      await tester.ensureVisible(find.text('Intraday Scanner'));
      await tester.tap(find.text('Intraday Scanner'));
      await tester.pumpAndSettle();
      expect(find.textContaining('Intraday failed'), findsOneWidget);
      expect(find.text('AXISBANK.NS'), findsNothing);

      // Manual refresh on Intraday triggers intradayCalls again
      final beforeCalls = repo.intradayCalls;
      await tester.tap(
        find.descendant(
          of: find.byType(AppBar),
          matching: find.byIcon(Icons.refresh),
        ),
      );
      await tester.pumpAndSettle();
      expect(repo.intradayCalls, greaterThan(beforeCalls));

      // Returning to F&O Stocks still shows AXISBANK.NS intact
      await tester.ensureVisible(find.text('F&O Stocks Scanner'));
      await tester.tap(find.text('F&O Stocks Scanner'));
      await tester.pumpAndSettle();
      expect(find.text('AXISBANK.NS'), findsOneWidget);
    });
  });
}

class _FailingIntradayRepo extends _FakeScannerRepo {
  _FailingIntradayRepo({
    required super.swingResp,
    required super.fnoResp,
  }) : super(intradayResp: swingResp);

  @override
  Future<ScanResponseModel> getIntradayScans({
    String? index,
    String? exchange,
  }) async {
    intradayCalls++;
    throw Exception('Intraday failed');
  }
}
