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

ScanResultModel _fnoItem(String symbol, String signal, double score) {
  return ScanResultModel.fromJson({
    'symbol': symbol,
    'signal': signal,
    'score': score,
    'confidence': 80.0,
    'price': 800.0,
    'entry': 800.0,
    'sl': 770.0,
    'target_1': 860.0,
    'trend': 'BULLISH',
    'volume': '2.1M',
    'sector': 'Banking',
    'risk_grade': 'MODERATE',
    'risk_reward': '1:2.0',
    'timestamp': '2026-12-12 14:00',
  });
}

ScanResponseModel _resp({
  required List<ScanResultModel> results,
  bool isScanning = false,
  bool isStale = false,
  String status = 'COMPLETED',
}) {
  return ScanResponseModel(
    totalScanned: 218,
    totalUniverse: 218,
    qualifiedCount: results.length,
    filterRejectedCount: 0,
    noDataCount: 0,
    rejectedCount: 0,
    waitCount: 0,
    errorCount: 0,
    marketQuality: results.isEmpty && isScanning ? 'UNAVAILABLE' : 'HIGH',
    execTime: 0.2,
    qualifiedResults: results,
    lastUpdated: '2026-12-12 14:00:00',
    isStale: isStale,
    isScanning: isScanning,
    provider: 'Paytm Money',
    providerHealth: 'HEALTHY',
    fallbackUsed: false,
    paytmAuthenticated: true,
    marketStatus: 'OPEN',
    status: status,
  );
}

class _SequenceFnoRepo extends ScannerRepository {
  final List<ScanResponseModel> fnoResponses;
  int fnoCalls = 0;
  int swingCalls = 0;
  int intradayCalls = 0;

  _SequenceFnoRepo(this.fnoResponses);

  @override
  Future<ScanResponseModel> getSwingScans({String? universe}) async {
    if (universe == 'F&O Stocks') {
      final idx = fnoCalls < fnoResponses.length
          ? fnoCalls
          : fnoResponses.length - 1;
      fnoCalls++;
      return fnoResponses[idx];
    }
    swingCalls++;
    return _resp(results: [_fnoItem('TCS.NS', 'BUY', 90)]);
  }

  @override
  Future<ScanResponseModel> getIntradayScans({
    String? index,
    String? exchange,
  }) async {
    intradayCalls++;
    return _resp(results: [_fnoItem('ICICIBANK.NS', 'SELL', 85)]);
  }
}

class _FakeStopwatch implements Stopwatch {
  Duration _elapsed = Duration.zero;
  bool _isRunning = false;
  int startCount = 0;
  int stopCount = 0;
  int resetCount = 0;

  void advance(Duration delta) {
    if (_isRunning) {
      _elapsed += delta;
    }
  }

  @override
  Duration get elapsed => _elapsed;

  @override
  int get elapsedMicroseconds => _elapsed.inMicroseconds;

  @override
  int get elapsedMilliseconds => _elapsed.inMilliseconds;

  @override
  int get elapsedTicks => _elapsed.inMicroseconds;

  @override
  int get frequency => 1000000;

  @override
  bool get isRunning => _isRunning;

  @override
  void reset() {
    resetCount++;
    _elapsed = Duration.zero;
  }

  @override
  void start() {
    startCount++;
    _isRunning = true;
  }

  @override
  void stop() {
    stopCount++;
    _isRunning = false;
  }
}

class _DummyOrderRepo extends OrderRepository {
  @override
  Future<OrderBookResponseModel> fetchOrderBookWithStatus({
    bool liveOnly = false,
  }) async {
    return const OrderBookResponseModel(
      orders: [],
      status: 'OK',
      brokerConnected: true,
      providerHealth: 'HEALTHY',
    );
  }
}

class _DummyHoldingsRepo extends LiveHoldingsRepository {
  @override
  Future<LiveHoldingsResponseModel> fetchLiveHoldings() async {
    return const LiveHoldingsResponseModel(
      holdings: [],
      status: 'OK',
      source: 'LIVE_BROKER',
      brokerConnected: true,
      providerHealth: 'HEALTHY',
    );
  }
}

void main() {
  group('F&O Stocks Cold-Cache UX & Bounded Polling', () {
    testWidgets('1, 2, 5. Cold cache shows in-progress, polls, populates, and stops when is_scanning=false', (tester) async {
      final stopwatch = _FakeStopwatch();
      final repo = _SequenceFnoRepo([
        _resp(results: const [], isScanning: true, status: 'SCANNING'),
        _resp(
          results: [_fnoItem('SBIN.NS', 'BUY', 88)],
          isScanning: false,
          status: 'COMPLETED',
        ),
      ]);

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: ScannerScreen(
            repository: repo,
            orderRepository: _DummyOrderRepo(),
            liveHoldingsRepository: _DummyHoldingsRepo(),
            fnoPollInterval: const Duration(milliseconds: 500),
            fnoMaxPollDuration: const Duration(minutes: 6),
            fnoStopwatch: stopwatch,
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('F&O Stocks Scanner'));
      await tester.tap(find.text('F&O Stocks Scanner'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));
      await tester.pump();

      // Case A: cold cache in-progress UI & stopwatch started
      expect(find.text('F&O Stocks Scan in Progress'), findsOneWidget);
      expect(
        find.text('Scanning the 218-stock F&O universe. Results will appear automatically.'),
        findsOneWidget,
      );
      expect(find.text('No qualified F&O stock signals available.'), findsNothing);
      expect(repo.fnoCalls, equals(1));
      expect(stopwatch.isRunning, isTrue);
      expect(stopwatch.startCount, greaterThanOrEqualTo(1));

      // Wait for poll tick -> populated results & polling stops
      stopwatch.advance(const Duration(seconds: 15));
      await tester.pump(const Duration(milliseconds: 550));
      await tester.pumpAndSettle();
      expect(repo.fnoCalls, equals(2));
      expect(find.text('SBIN.NS'), findsOneWidget);
      expect(find.text('F&O Stocks Scan in Progress'), findsNothing);
      expect(stopwatch.isRunning, isFalse);
      expect(stopwatch.elapsed, equals(Duration.zero));

      // Additional time passes -> no extra poll calls after is_scanning=false
      await tester.pump(const Duration(milliseconds: 700));
      expect(repo.fnoCalls, equals(2));
    });

    testWidgets('3 & 11. Stale cached results + is_scanning=true keep cards visible with Refreshing banner in Light and Dark themes', (tester) async {
      for (final theme in [AppTheme.lightTheme, AppTheme.darkTheme]) {
        final repo = _SequenceFnoRepo([
          _resp(
            results: [_fnoItem('AXISBANK.NS', 'EARLY SELL', 84)],
            isScanning: true,
            isStale: true,
          ),
        ]);

        await tester.pumpWidget(
          MaterialApp(
            theme: theme,
            home: ScannerScreen(
              key: ValueKey(theme.brightness),
              repository: repo,
              orderRepository: _DummyOrderRepo(),
              liveHoldingsRepository: _DummyHoldingsRepo(),
              fnoPollInterval: const Duration(seconds: 15),
            ),
          ),
        );
        await tester.pumpAndSettle();

        await tester.ensureVisible(find.text('F&O Stocks Scanner'));
        await tester.tap(find.text('F&O Stocks Scanner'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));
        await tester.pump();

        expect(find.text('AXISBANK.NS'), findsOneWidget);
        expect(find.text('Refreshing F&O Scanner Data'), findsOneWidget);
        expect(find.textContaining('STALE DATA'), findsOneWidget);
        expect(tester.takeException(), isNull);
      }
    });

    testWidgets('4. Completed empty response (is_scanning=false) shows genuine empty state', (tester) async {
      final repo = _SequenceFnoRepo([
        _resp(results: const [], isScanning: false, status: 'COMPLETED'),
      ]);

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: ScannerScreen(
            repository: repo,
            orderRepository: _DummyOrderRepo(),
            liveHoldingsRepository: _DummyHoldingsRepo(),
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('F&O Stocks Scanner'));
      await tester.tap(find.text('F&O Stocks Scanner'));
      await tester.pumpAndSettle();

      expect(find.text('No qualified F&O stock signals available.'), findsOneWidget);
      expect(find.text('F&O Stocks Scan in Progress'), findsNothing);
    });

    testWidgets('6, 7 & 10. Leaving F&O cancels polling without resetting elapsed, returning checks elapsed and resumes safely', (tester) async {
      final stopwatch = _FakeStopwatch();
      final repo = _SequenceFnoRepo([
        _resp(results: const [], isScanning: true, status: 'SCANNING'),
        _resp(results: const [], isScanning: true, status: 'SCANNING'),
        _resp(
          results: [_fnoItem('HDFCBANK.NS', 'BUY', 87)],
          isScanning: false,
          status: 'COMPLETED',
        ),
      ]);

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: ScannerScreen(
            repository: repo,
            orderRepository: _DummyOrderRepo(),
            liveHoldingsRepository: _DummyHoldingsRepo(),
            fnoPollInterval: const Duration(milliseconds: 500),
            fnoMaxPollDuration: const Duration(minutes: 6),
            fnoStopwatch: stopwatch,
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Open F&O -> starts polling & stopwatch
      await tester.ensureVisible(find.text('F&O Stocks Scanner'));
      await tester.tap(find.text('F&O Stocks Scanner'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));
      await tester.pump();
      expect(repo.fnoCalls, equals(1));
      stopwatch.advance(const Duration(minutes: 2));
      final resetCountBeforeLeave = stopwatch.resetCount;

      // Leave F&O to Swing Scanner -> polling timer cancels, elapsed preserved
      await tester.ensureVisible(find.text('Swing Scanner'));
      await tester.tap(find.text('Swing Scanner'));
      await tester.pumpAndSettle();
      expect(find.text('TCS.NS'), findsOneWidget);
      expect(stopwatch.resetCount, equals(resetCountBeforeLeave));
      expect(stopwatch.elapsed, equals(const Duration(minutes: 2)));

      stopwatch.advance(const Duration(minutes: 1));
      await tester.pump(const Duration(milliseconds: 700));
      expect(repo.fnoCalls, equals(1)); // did NOT poll while away

      // Also check Intraday unaffected
      await tester.ensureVisible(find.text('Intraday Scanner'));
      await tester.tap(find.text('Intraday Scanner'));
      await tester.pumpAndSettle();
      expect(find.text('ICICIBANK.NS'), findsOneWidget);

      // Return to F&O with 3m elapsed (< 6m) -> preserves elapsed & resumes polling
      await tester.ensureVisible(find.text('F&O Stocks Scanner'));
      await tester.tap(find.text('F&O Stocks Scanner'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));
      await tester.pump();
      expect(stopwatch.resetCount, equals(resetCountBeforeLeave));
      expect(stopwatch.elapsed, equals(const Duration(minutes: 3)));

      await tester.pump(const Duration(milliseconds: 550));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 550));
      await tester.pumpAndSettle();
      expect(find.text('HDFCBANK.NS'), findsOneWidget);
    });

    testWidgets('6b. Returning to F&O after max duration elapsed away triggers timeout without resuming polling', (tester) async {
      final stopwatch = _FakeStopwatch();
      final repo = _SequenceFnoRepo([
        _resp(
          results: [_fnoItem('INFY.NS', 'WATCH', 75)],
          isScanning: true,
          isStale: true,
        ),
      ]);

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: ScannerScreen(
            repository: repo,
            orderRepository: _DummyOrderRepo(),
            liveHoldingsRepository: _DummyHoldingsRepo(),
            fnoPollInterval: const Duration(milliseconds: 500),
            fnoMaxPollDuration: const Duration(minutes: 6),
            fnoStopwatch: stopwatch,
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('F&O Stocks Scanner'));
      await tester.tap(find.text('F&O Stocks Scanner'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));
      await tester.pump();
      expect(repo.fnoCalls, equals(1));

      // Leave F&O, advance monotonic stopwatch past 6 minutes, then return
      await tester.ensureVisible(find.text('Swing Scanner'));
      await tester.tap(find.text('Swing Scanner'));
      await tester.pumpAndSettle();
      stopwatch.advance(const Duration(minutes: 6));

      await tester.ensureVisible(find.text('F&O Stocks Scanner'));
      await tester.tap(find.text('F&O Stocks Scanner'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));
      await tester.pump();

      expect(find.text('INFY.NS'), findsOneWidget);
      expect(find.textContaining('timed out'), findsOneWidget);
      await tester.pump(const Duration(milliseconds: 700));
      expect(repo.fnoCalls, equals(1));
    });

    testWidgets('8 & 9. Max polling duration enforced via Stopwatch, preserves cached results, manual refresh resets Stopwatch', (tester) async {
      final stopwatch = _FakeStopwatch();
      final repo = _SequenceFnoRepo([
        _resp(
          results: [_fnoItem('RELIANCE.NS', 'WATCH', 76)],
          isScanning: true,
          isStale: true,
        ),
        _resp(
          results: [_fnoItem('RELIANCE.NS', 'WATCH', 76)],
          isScanning: true,
          isStale: true,
        ),
        _resp(
          results: [_fnoItem('RELIANCE.NS', 'BUY', 91)],
          isScanning: false,
          status: 'COMPLETED',
        ),
      ]);

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: ScannerScreen(
            repository: repo,
            orderRepository: _DummyOrderRepo(),
            liveHoldingsRepository: _DummyHoldingsRepo(),
            fnoPollInterval: const Duration(milliseconds: 450),
            fnoMaxPollDuration: const Duration(minutes: 6),
            fnoStopwatch: stopwatch,
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('F&O Stocks Scanner'));
      await tester.tap(find.text('F&O Stocks Scanner'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));
      await tester.pump();
      expect(repo.fnoCalls, equals(1));

      // Advance monotonic stopwatch past 6 minutes -> next timer check times out
      stopwatch.advance(const Duration(minutes: 6));
      await tester.pump(const Duration(milliseconds: 500));
      await tester.pump();
      final callsAtTimeout = repo.fnoCalls;
      expect(find.text('RELIANCE.NS'), findsOneWidget);
      expect(find.textContaining('timed out'), findsOneWidget);
      expect(stopwatch.isRunning, isFalse);

      await tester.pump(const Duration(milliseconds: 600));
      expect(repo.fnoCalls, equals(callsAtTimeout));

      // Manual refresh resets Stopwatch & timeout and fetches completed result
      final resetsBeforeRefresh = stopwatch.resetCount;
      await tester.tap(
        find.descendant(
          of: find.byType(AppBar),
          matching: find.byIcon(Icons.refresh),
        ),
      );
      await tester.pumpAndSettle();
      expect(stopwatch.resetCount, greaterThan(resetsBeforeRefresh));
      expect(repo.fnoCalls, greaterThan(callsAtTimeout));
      expect(find.text('BUY'), findsWidgets);
    });
  });
}
