import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/theme/app_theme.dart';
import 'package:mobile/data/models/scan_response_model.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/presentation/screens/scanner/scanner_screen.dart';
import 'package:mobile/presentation/screens/scanner/widgets/scanner_summary_panel.dart';
import 'package:mobile/presentation/widgets/unified_scanner_card.dart';

ScanResultModel _makeItem({
  required String symbol,
  required String signal,
  double? score = 80.0,
  double? confidence = 75.0,
  double? price = 500.0,
  double? entry = 500.0,
  double? sl = 480.0,
  double? target1 = 540.0,
}) {
  return ScanResultModel.fromJson({
    'symbol': symbol,
    'signal': signal,
    'score': score,
    'confidence': confidence,
    'price': price,
    'entry': entry,
    'sl': sl,
    'target_1': target1,
    'sector': 'IT Services',
    'risk_grade': 'MODERATE',
    'risk_reward': '1:2.0',
    'timestamp': '2026-12-12 10:00',
  });
}

void main() {
  group('Scanner Signal Visibility & Today\'s Best Filtering', () {
    test('1 & 2. Swing and Intraday preserve BUY, SELL, and WATCH variants', () {
      final items = [
        _makeItem(symbol: 'A.NS', signal: 'BUY', score: 90),
        _makeItem(symbol: 'B.NS', signal: 'STRONG_BUY', score: 88),
        _makeItem(symbol: 'C.NS', signal: 'INSTITUTIONAL_BUY', score: 86),
        _makeItem(symbol: 'D.NS', signal: 'SELL', score: 84),
        _makeItem(symbol: 'E.NS', signal: 'STRONG_SELL', score: 82),
        _makeItem(symbol: 'F.NS', signal: 'INSTITUTIONAL_SELL', score: 80),
        _makeItem(symbol: 'G.NS', signal: 'EARLY SELL', score: 78),
        _makeItem(symbol: 'H.NS', signal: 'WATCH', score: 76),
        _makeItem(symbol: 'I.NS', signal: 'READY', score: 74),
      ];

      final datasets = ScannerScreen.buildTabDatasets(
        swingResults: items,
        intradayResults: items,
      );

      expect(datasets.swingList.length, equals(9));
      expect(datasets.intradayList.length, equals(9));
      expect(datasets.todaysBestAllCount, equals(9));
      expect(datasets.todaysBestBuyCount, equals(3));
      expect(datasets.todaysBestSellCount, equals(4));
      expect(datasets.todaysBestWatchCount, equals(2));
    });

    test('3 & 4. Today\'s Best ALL includes all categories & SELL filter finds SELL below top 10 BUY', () {
      final items = <ScanResultModel>[
        for (int i = 1; i <= 11; i++)
          _makeItem(symbol: 'BUY$i.NS', signal: 'BUY', score: 95.0 - i),
        _makeItem(symbol: 'SELL1.NS', signal: 'SELL', score: 70.0),
        _makeItem(symbol: 'SELL2.NS', signal: 'EARLY SELL', score: 65.0),
        _makeItem(symbol: 'WATCH1.NS', signal: 'WATCH', score: 60.0),
        _makeItem(symbol: 'READY1.NS', signal: 'READY', score: 55.0),
      ];

      final allDatasets = ScannerScreen.buildTabDatasets(
        swingResults: items,
        todaysBestFilter: 'ALL',
      );
      expect(allDatasets.todaysBestList.length, equals(10));
      expect(allDatasets.todaysBestAllCount, equals(15));
      expect(allDatasets.todaysBestBuyCount, equals(11));
      expect(allDatasets.todaysBestSellCount, equals(2));
      expect(allDatasets.todaysBestWatchCount, equals(2));

      // Filtering happens BEFORE .take(10), so SELL1 & SELL2 appear!
      final sellDatasets = ScannerScreen.buildTabDatasets(
        swingResults: items,
        todaysBestFilter: 'SELL',
      );
      expect(
        sellDatasets.todaysBestList.map((e) => e.symbol).toList(),
        equals(['SELL1.NS', 'SELL2.NS']),
      );
    });

    test('5, 6 & 7. BUY, SELL, and WATCH filters map exact variants', () {
      final items = [
        _makeItem(symbol: 'B1.NS', signal: 'BUY', score: 90),
        _makeItem(symbol: 'B2.NS', signal: 'STRONG_BUY', score: 89),
        _makeItem(symbol: 'B3.NS', signal: 'INSTITUTIONAL_BUY', score: 88),
        _makeItem(symbol: 'S1.NS', signal: 'SELL', score: 87),
        _makeItem(symbol: 'S2.NS', signal: 'STRONG_SELL', score: 86),
        _makeItem(symbol: 'S3.NS', signal: 'INSTITUTIONAL_SELL', score: 85),
        _makeItem(symbol: 'S4.NS', signal: 'EARLY SELL', score: 84),
        _makeItem(symbol: 'W1.NS', signal: 'WATCH', score: 83),
        _makeItem(symbol: 'W2.NS', signal: 'READY', score: 82),
      ];

      final buyDs = ScannerScreen.buildTabDatasets(
        swingResults: items,
        todaysBestFilter: 'BUY',
      );
      expect(buyDs.todaysBestList.map((e) => e.symbol), ['B1.NS', 'B2.NS', 'B3.NS']);

      final sellDs = ScannerScreen.buildTabDatasets(
        swingResults: items,
        todaysBestFilter: 'SELL',
      );
      expect(sellDs.todaysBestList.map((e) => e.symbol), ['S1.NS', 'S2.NS', 'S3.NS', 'S4.NS']);

      final watchDs = ScannerScreen.buildTabDatasets(
        swingResults: items,
        todaysBestFilter: 'WATCH',
      );
      expect(watchDs.todaysBestList.map((e) => e.symbol), ['W1.NS', 'W2.NS']);
    });
  });

  group('UnifiedScannerCard & ScannerSummaryPanel UI Verification', () {
    testWidgets('8, 9 & 10. Summary counts and BUY/SELL/WATCH badge colors', (tester) async {
      final resp = ScanResponseModel.fromJson({
        'status': 'COMPLETED',
        'market_quality': 'HIGH',
        'total_scanned': 3,
        'total_universe': 3,
        'qualified_results': [
          {'symbol': 'RELIANCE', 'signal': 'BUY', 'price': 2500.0, 'score': 88.0},
          {'symbol': 'INFY', 'signal': 'EARLY SELL', 'price': 1500.0, 'score': 82.0},
          {'symbol': 'TCS', 'signal': 'READY', 'price': 3500.0, 'score': 75.0},
        ],
      });

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: Scaffold(
            body: SingleChildScrollView(
              child: Column(
                children: [
                  ScannerSummaryPanel(response: resp, universeName: 'NIFTY 200'),
                  UnifiedScannerCard(
                    item: resp.qualifiedResults[0],
                    rank: 1,
                    onTap: () {},
                  ),
                  UnifiedScannerCard(
                    item: resp.qualifiedResults[1],
                    rank: 2,
                    onTap: () {},
                  ),
                  UnifiedScannerCard(
                    item: resp.qualifiedResults[2],
                    rank: 3,
                    onTap: () {},
                  ),
                ],
              ),
            ),
          ),
        ),
      );

      expect(find.text('3'), findsOneWidget); // Qualified
      expect(find.text('1'), findsNWidgets(3)); // 1 BUY, 1 SELL, 1 WATCH

      final buyText = tester.widget<Text>(find.text('BUY').last);
      expect(buyText.style?.color, equals(const Color(0xFF10B981)));

      final sellText = tester.widget<Text>(find.text('EARLY SELL'));
      expect(sellText.style?.color, equals(const Color(0xFFEF4444)));

      final watchText = tester.widget<Text>(find.text('READY'));
      expect(watchText.style?.color, equals(const Color(0xFFD97706)));
    });

    testWidgets('11. Missing price/entry/SL/target render -- without fabrication', (tester) async {
      final item = _makeItem(
        symbol: 'HDFCBANK',
        signal: 'SELL',
        price: null,
        entry: null,
        sl: null,
        target1: null,
        score: null,
        confidence: null,
      );

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: Scaffold(
            body: UnifiedScannerCard(item: item, rank: 1, onTap: () {}),
          ),
        ),
      );

      expect(find.text('--'), findsNWidgets(6));
      expect(find.textContaining('₹'), findsNothing);
    });

    testWidgets('12 & 13. Renders cleanly at 360px and 393px in Light and Dark themes', (tester) async {
      final item = _makeItem(symbol: 'TATAMOTORS', signal: 'SELL');

      for (final width in [360.0, 393.0]) {
        for (final theme in [AppTheme.lightTheme, AppTheme.darkTheme]) {
          tester.view.physicalSize = Size(width, 800);
          tester.view.devicePixelRatio = 1.0;

          await tester.pumpWidget(
            MaterialApp(
              theme: theme,
              home: Scaffold(
                body: SingleChildScrollView(
                  child: UnifiedScannerCard(
                    item: item,
                    rank: 1,
                    isHeld: true,
                    onTap: () {},
                    onCompareSelect: (_) {},
                  ),
                ),
              ),
            ),
          );

          expect(tester.takeException(), isNull);
          expect(find.text('TATAMOTORS'), findsOneWidget);
          expect(find.text('SELL'), findsOneWidget);
        }
      }

      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
    });
  });
}
