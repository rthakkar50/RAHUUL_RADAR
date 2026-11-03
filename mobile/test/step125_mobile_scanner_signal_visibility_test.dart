import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/presentation/screens/scanner/scanner_screen.dart';
import 'package:mobile/presentation/widgets/unified_scanner_card.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('STEP 125 — Mobile Swing Scanner Signal Visibility', () {
    test('1. READY is retained by the Swing signal filter', () {
      expect(ScannerScreen.isSupportedSwingSignal('READY'), isTrue);
      expect(ScannerScreen.isSupportedSwingSignal('ready'), isTrue);
      expect(ScannerScreen.isSupportedSwingSignal('  READY  '), isTrue);
    });

    test('2. EARLY SELL is retained by the Swing signal filter', () {
      expect(ScannerScreen.isSupportedSwingSignal('EARLY SELL'), isTrue);
      expect(ScannerScreen.isSupportedSwingSignal('early sell'), isTrue);
      expect(ScannerScreen.isSupportedSwingSignal('  EARLY SELL  '), isTrue);
    });

    test('3. Existing BUY, SELL and WATCH variants remain supported', () {
      final supportedVariants = [
        'BUY',
        'STRONG_BUY',
        'INSTITUTIONAL_BUY',
        'SELL',
        'STRONG_SELL',
        'INSTITUTIONAL_SELL',
        'WATCH',
      ];

      for (final sig in supportedVariants) {
        expect(ScannerScreen.isSupportedSwingSignal(sig), isTrue,
            reason: '$sig should be supported');
        expect(ScannerScreen.isSupportedSwingSignal(sig.toLowerCase()), isTrue,
            reason: '${sig.toLowerCase()} should be supported via case normalization');
      }
    });

    test('4. Unknown signals are rejected consistently', () {
      final unsupported = [
        'UNKNOWN',
        'NEUTRAL',
        'HOLD',
        'EXIT',
        'INVALID',
        '',
        '   ',
      ];

      for (final sig in unsupported) {
        expect(ScannerScreen.isSupportedSwingSignal(sig), isFalse,
            reason: '$sig should not be accepted as a qualified swing signal');
      }
    });

    testWidgets('5. The displayed signal label is preserved without mutation or truncation',
        (WidgetTester tester) async {
      final readyPayload = {
        'Symbol': 'TATAMOTORS.NS',
        'Company': 'TATAMOTORS',
        'Sector': 'AUTO',
        'Price': 950.0,
        'Signal': 'READY',
        'Score': 78.5,
        'Raw Score': 78.5,
        'Confidence': 72.0,
        'Trend': 'BULLISH',
        'Volume': '1.2M',
        'Risk Reward': '1:2.5',
        'RS Score': 75.0,
        'Entry': 950.0,
        'Stop Loss': 930.0,
        'Target 1': 990.0,
        'Target 2': 1010.0,
        'Target 3': 1030.0,
        'Trade Grade': 'A',
        'Risk Grade': 'LOW',
        'Timestamp': 'LIVE',
      };

      final earlySellPayload = {
        'Symbol': 'INFY.NS',
        'Company': 'INFY',
        'Sector': 'IT',
        'Price': 1800.0,
        'Signal': 'EARLY SELL',
        'Score': 81.0,
        'Raw Score': 81.0,
        'Confidence': 75.0,
        'Trend': 'BEARISH',
        'Volume': '2.3M',
        'Risk Reward': '1:2.0',
        'RS Score': 65.0,
        'Entry': 1800.0,
        'Stop Loss': 1840.0,
        'Target 1': 1720.0,
        'Target 2': 1680.0,
        'Target 3': 1640.0,
        'Trade Grade': 'A',
        'Risk Grade': 'MEDIUM',
        'Timestamp': 'LIVE',
      };

      final readyItem = ScanResultModel.fromJson(readyPayload);
      final earlySellItem = ScanResultModel.fromJson(earlySellPayload);

      // Verify that parsed model preserves exact canonical signal strings
      expect(readyItem.signal, equals('READY'));
      expect(readyItem.displaySignal, equals('READY'));
      expect(earlySellItem.signal, equals('EARLY SELL'));
      expect(earlySellItem.displaySignal, equals('EARLY SELL'));

      // Render cards in widget tester to confirm no visual rendering crashes
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: SingleChildScrollView(
              child: Column(
                children: [
                  UnifiedScannerCard(
                    item: readyItem,
                    rank: 1,
                    scannerType: 'Swing',
                    onTap: () {},
                  ),
                  UnifiedScannerCard(
                    item: earlySellItem,
                    rank: 2,
                    scannerType: 'Swing',
                    onTap: () {},
                  ),
                ],
              ),
            ),
          ),
        ),
      );

      // Verify badge text displays the exact unmodified signal label
      expect(find.text('READY'), findsOneWidget);
      expect(find.text('EARLY SELL'), findsOneWidget);
    });
  });
}
