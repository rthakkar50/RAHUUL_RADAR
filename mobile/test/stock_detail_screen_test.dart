import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/theme/app_theme.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/presentation/screens/fno/fno_screen.dart';
import 'package:mobile/presentation/screens/stock_detail/stock_detail_screen.dart';

ScanResultModel _sampleResult({
  Map<String, dynamic> indicators = const {},
  Map<String, dynamic> scores = const {},
  List<String> whySelected = const [],
  double? price = 1520.5,
  double? score = 84.0,
  double? confidence = 88.0,
}) {
  return ScanResultModel(
    symbol: 'INFY.NS',
    company: 'Infosys Ltd',
    sector: 'IT',
    exchange: 'NSE',
    status: 'CACHED',
    provider: 'Paytm Money',
    price: price,
    signal: 'BUY',
    score: score,
    confidence: confidence,
    trend: 'BULLISH',
    volume: '3.2M',
    riskReward: '1:2.5',
    entry: 1520.5,
    stopLoss: 1475.0,
    target1: 1580.0,
    target2: 1620.0,
    target3: 1660.0,
    tradeGrade: 'A',
    riskGrade: 'LOW',
    timestamp: '2026-12-12 15:15',
    whySelected: whySelected,
    scores: scores,
    indicators: indicators,
  );
}

List<StockOhlcvCandle> _validCandles() => [
  StockOhlcvCandle(
    timestamp: DateTime(2026, 12, 10),
    open: 1500,
    high: 1525,
    low: 1490,
    close: 1515,
    volume: 100000,
  ),
  StockOhlcvCandle(
    timestamp: DateTime(2026, 12, 11),
    open: 1515,
    high: 1535,
    low: 1505,
    close: 1520.5,
    volume: 120000,
  ),
];

void main() {
  group('STAGE-09A-1 StockDetailScreen Real Data Validation', () {
    testWidgets('1 & 5. Real OHLCV data renders and timeframe selection requests new data', (tester) async {
      final requested = <String>[];
      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: StockDetailScreen(
            result: _sampleResult(
              indicators: {'ema_9': 1512.4, 'ema_20': 1498.2, 'rsi': 61.5, 'delivery_pct': 54.2},
              scores: {'trend': 86, 'momentum': 82},
              whySelected: ['Trend aligned above 20 EMA'],
            ),
            ohlcvLoader: (symbol, tf) async {
              requested.add('$symbol:$tf');
              return _validCandles();
            },
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(requested, contains('INFY.NS:Daily'));
      expect(
        find.byWidgetPredicate(
          (w) => w is CustomPaint && w.painter is RealOhlcvChartPainter,
        ),
        findsOneWidget,
      );
      expect(find.text('CHART DATA UNAVAILABLE'), findsNothing);
      expect(find.text('EMA 9: 1512.4'), findsOneWidget);
      expect(find.text('EMA 20: 1498.2'), findsOneWidget);
      expect(find.text('RSI: 61.5'), findsOneWidget);
      expect(find.textContaining('Delivery: 54.2%'), findsOneWidget);
      expect(find.text('• Trend aligned above 20 EMA'), findsOneWidget);

      await tester.tap(find.text('Weekly'));
      await tester.pumpAndSettle();
      expect(requested, contains('INFY.NS:Weekly'));
    });

    testWidgets('2 & 4. Missing OHLCV and missing indicators/scores render explicit unavailable/N/A states', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: StockDetailScreen(
            result: _sampleResult(price: null, score: null, confidence: null),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('CHART DATA UNAVAILABLE'), findsOneWidget);
      expect(find.text('Price Unavailable'), findsOneWidget);
      expect(find.text('Change: N/A'), findsOneWidget);
      expect(find.text('EMA 9: N/A'), findsOneWidget);
      expect(find.text('EMA 20: N/A'), findsOneWidget);
      expect(find.text('VWAP: N/A'), findsOneWidget);
      expect(find.text('RSI: N/A'), findsOneWidget);
      expect(find.textContaining('Delivery: N/A'), findsOneWidget);
      expect(find.text('Score breakdown data unavailable.'), findsOneWidget);
      expect(find.text('Corporate news feed unavailable for INFY.NS.'), findsOneWidget);
      expect(find.text('Live sector peer comparison unavailable (IT).'), findsOneWidget);
      expect(find.textContaining('+₹58.40'), findsNothing);
      expect(find.textContaining('68.4%'), findsNothing);
      expect(find.textContaining('4,520.0'), findsNothing);
    });

    testWidgets('3. Invalid OHLCV candles do not crash and show integrity unavailable message', (tester) async {
      final badCandles = [
        StockOhlcvCandle(
          timestamp: DateTime(2026, 12, 10),
          open: double.nan,
          high: 100,
          low: 90,
          close: 95,
        ),
        StockOhlcvCandle(
          timestamp: DateTime(2026, 12, 11),
          open: 100,
          high: 90, // invalid high < low
          low: 95,
          close: 98,
        ),
      ];

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: StockDetailScreen(
            result: _sampleResult(),
            initialCandles: badCandles,
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('CHART DATA UNAVAILABLE'), findsOneWidget);
      expect(
        find.text('Received candle data failed OHLCV integrity validation.'),
        findsOneWidget,
      );
      expect(tester.takeException(), isNull);
    });

    testWidgets('6. OHLCV loader error displays safe error state', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: StockDetailScreen(
            result: _sampleResult(),
            ohlcvLoader: (symbol, tf) async => throw Exception('HTTP 503'),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('OHLCV DATA ERROR'), findsOneWidget);
      expect(find.text('Unable to load historical candles.'), findsOneWidget);
    });

    testWidgets('7. Watchlist, Alert, and Share are disabled and cannot claim persistence', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: StockDetailScreen(result: _sampleResult()),
        ),
      );
      await tester.pumpAndSettle();

      final starBtn = tester.widget<IconButton>(
        find.widgetWithIcon(IconButton, Icons.star_border),
      );
      final alertBtn = tester.widget<IconButton>(
        find.widgetWithIcon(IconButton, Icons.notifications_none),
      );
      final shareBtn = tester.widget<IconButton>(
        find.widgetWithIcon(IconButton, Icons.share),
      );

      expect(starBtn.onPressed, isNull);
      expect(alertBtn.onPressed, isNull);
      expect(shareBtn.onPressed, isNull);
      expect(find.textContaining('added to Watchlist'), findsNothing);
      expect(find.textContaining('Price Alert set'), findsNothing);
      expect(find.textContaining('to clipboard'), findsNothing);
    });

    testWidgets('8 & 9. Light and Dark themes render cleanly and F&O Workspace navigates', (tester) async {
      for (final theme in [AppTheme.lightTheme, AppTheme.darkTheme]) {
        await tester.pumpWidget(
          MaterialApp(
            theme: theme,
            home: StockDetailScreen(result: _sampleResult()),
          ),
        );
        await tester.pumpAndSettle();
        expect(find.text('INFY.NS'), findsOneWidget);
        expect(tester.takeException(), isNull);
      }

      await tester.tap(find.text('F&O Workspace'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.byType(FnoScreen), findsOneWidget);
    });
  });
}
