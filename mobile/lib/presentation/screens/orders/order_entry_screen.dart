import 'package:flutter/material.dart';
import '../../../core/config/qa_config.dart';
import '../../../data/models/scan_result_model.dart';
import '../../../data/repositories/order_repository.dart';

class OrderEntryScreen extends StatefulWidget {
  final ScanResultModel? scanResult;
  final OrderRepository? orderRepository;

  const OrderEntryScreen({super.key, this.scanResult, this.orderRepository});

  @override
  State<OrderEntryScreen> createState() => _OrderEntryScreenState();
}

class _OrderEntryScreenState extends State<OrderEntryScreen> {
  late final OrderRepository _orderRepo =
      widget.orderRepository ?? OrderRepository();
  final TextEditingController _symbolController = TextEditingController();
  final TextEditingController _qtyController = TextEditingController(
    text: '25',
  );
  final TextEditingController _priceController = TextEditingController(
    text: '0.00',
  );
  final TextEditingController _slController = TextEditingController(
    text: '0.00',
  );
  final TextEditingController _targetController = TextEditingController(
    text: '0.00',
  );
  final TextEditingController _triggerController = TextEditingController(
    text: '0.00',
  );

  String _side = 'BUY'; // BUY / SELL
  String _orderType = 'LIMIT'; // MARKET, LIMIT, SL, SL-M
  bool _isExecuting = false;

  bool get _isLiveExecutionBlocked =>
      widget.orderRepository == null && !QaConfig.isQaMode;

  @override
  void initState() {
    super.initState();
    if (widget.scanResult != null) {
      final scan = widget.scanResult!;
      _symbolController.text = scan.symbol;
      final sigUpper = scan.signal?.trim().toUpperCase() ?? '';
      if (sigUpper.contains('SELL')) {
        _side = 'SELL';
      } else if (sigUpper.contains('BUY')) {
        _side = 'BUY';
      }
      _priceController.text = scan.price != null
          ? scan.price!.toStringAsFixed(2)
          : '';
      _slController.text = scan.stopLoss != null
          ? scan.stopLoss!.toStringAsFixed(2)
          : '';
      _targetController.text = scan.target1 != null
          ? scan.target1!.toStringAsFixed(2)
          : '';
    } else {
      _symbolController.text = 'DIVISLAB';
      _priceController.text = '4850.00';
      _slController.text = '4750.00';
      _targetController.text = '5050.00';
    }
  }

  @override
  void dispose() {
    _symbolController.dispose();
    _qtyController.dispose();
    _priceController.dispose();
    _slController.dispose();
    _targetController.dispose();
    _triggerController.dispose();
    super.dispose();
  }

  ({
    bool valid,
    String? symbol,
    int? quantity,
    double price,
    double triggerPrice,
    double? stopLoss,
    String? error,
  }) _validateOrderInputs() {
    final sym = _symbolController.text.trim().toUpperCase();
    if (sym.isEmpty) {
      return (
        valid: false,
        symbol: null,
        quantity: null,
        price: 0.0,
        triggerPrice: 0.0,
        stopLoss: null,
        error: 'Symbol is required.',
      );
    }

    final qty = int.tryParse(_qtyController.text.trim());
    if (qty == null || qty <= 0) {
      return (
        valid: false,
        symbol: sym,
        quantity: null,
        price: 0.0,
        triggerPrice: 0.0,
        stopLoss: null,
        error: 'Quantity must be a positive whole number.',
      );
    }

    final priceText = _priceController.text.trim();
    final price = priceText.isEmpty ? 0.0 : (double.tryParse(priceText) ?? -1.0);
    if (!price.isFinite || price < 0) {
      return (
        valid: false,
        symbol: sym,
        quantity: qty,
        price: 0.0,
        triggerPrice: 0.0,
        stopLoss: null,
        error: 'Entry Price must be a valid non-negative number.',
      );
    }
    if ((_orderType == 'LIMIT' || _orderType == 'SL') && price <= 0) {
      return (
        valid: false,
        symbol: sym,
        quantity: qty,
        price: price,
        triggerPrice: 0.0,
        stopLoss: null,
        error: '$_orderType orders require a positive Limit/Entry Price.',
      );
    }

    final trigText = _triggerController.text.trim();
    final triggerPrice =
        trigText.isEmpty ? 0.0 : (double.tryParse(trigText) ?? -1.0);
    if (!triggerPrice.isFinite || triggerPrice < 0) {
      return (
        valid: false,
        symbol: sym,
        quantity: qty,
        price: price,
        triggerPrice: 0.0,
        stopLoss: null,
        error: 'Trigger Price must be a valid non-negative number.',
      );
    }
    if ((_orderType == 'SL' || _orderType == 'SL-M') && triggerPrice <= 0) {
      return (
        valid: false,
        symbol: sym,
        quantity: qty,
        price: price,
        triggerPrice: triggerPrice,
        stopLoss: null,
        error: '$_orderType orders require a positive Trigger Price.',
      );
    }

    final slCheck = _validateStopLoss();
    if (!slCheck.valid) {
      return (
        valid: false,
        symbol: sym,
        quantity: qty,
        price: price,
        triggerPrice: triggerPrice,
        stopLoss: null,
        error: slCheck.error,
      );
    }

    return (
      valid: true,
      symbol: sym,
      quantity: qty,
      price: _orderType == 'MARKET' || _orderType == 'SL-M' ? 0.0 : price,
      triggerPrice:
          _orderType == 'SL' || _orderType == 'SL-M' ? triggerPrice : 0.0,
      stopLoss: slCheck.stopLoss,
      error: null,
    );
  }

  ({bool valid, double? stopLoss, String? error}) _validateStopLoss() {
    final raw = _slController.text.trim();
    final parsed = raw.isEmpty ? null : double.tryParse(raw);

    if (_side == 'BUY') {
      if (raw.isEmpty || parsed == null || !parsed.isFinite || parsed <= 0) {
        return (
          valid: false,
          stopLoss: null,
          error: 'Invalid Stop Loss: BUY orders require a finite positive Stop Loss.',
        );
      }
      return (valid: true, stopLoss: parsed, error: null);
    }

    // SELL: allow empty for legitimate exit/closing orders; reject malformed/negative/non-finite
    if (raw.isEmpty) {
      return (valid: true, stopLoss: null, error: null);
    }
    if (parsed == null || !parsed.isFinite || parsed < 0) {
      return (
        valid: false,
        stopLoss: null,
        error: 'Invalid Stop Loss: must be a finite non-negative number.',
      );
    }
    return (valid: true, stopLoss: parsed, error: null);
  }

  void _showValidationError(String message) {
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(message),
        backgroundColor: Colors.redAccent,
      ),
    );
  }

  void _showOrderConfirmation() {
    final check = _validateOrderInputs();
    if (!check.valid) {
      _showValidationError(check.error!);
      return;
    }

    final qty = check.quantity!;
    final price = double.tryParse(_priceController.text) ?? 0.0;
    final sl = check.stopLoss ?? 0.0;
    final risk = (price - sl).abs() * qty;

    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: const Color(0xFF161B22),
        title: Row(
          children: [
            Icon(
              _side == 'BUY' ? Icons.arrow_upward : Icons.arrow_downward,
              color: _side == 'BUY' ? Colors.greenAccent : Colors.redAccent,
            ),
            const SizedBox(width: 8),
            Text(
              'Confirm $_side Order',
              style: const TextStyle(
                color: Colors.white,
                fontWeight: FontWeight.bold,
              ),
            ),
          ],
        ),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _confRow('Symbol', _symbolController.text, Colors.white),
            _confRow('Order Type', _orderType, Colors.cyanAccent),
            _confRow('Quantity', '$qty', Colors.white),
            _confRow(
              'Price',
              '₹${price.toStringAsFixed(2)}',
              Colors.blueAccent,
            ),
            _confRow(
              'Stop Loss',
              '₹${sl.toStringAsFixed(2)}',
              Colors.redAccent,
            ),
            if (_orderType == 'SL' || _orderType == 'SL-M')
              _confRow(
                'Trigger Price',
                '₹${check.triggerPrice.toStringAsFixed(2)}',
                Colors.amberAccent,
              ),
            _confRow(
              'Target',
              'Not sent (unsupported by API)',
              Colors.grey,
            ),
            const Divider(color: Colors.white10),
            _confRow(
              'Total Max Risk',
              '₹${risk.toStringAsFixed(2)}',
              Colors.redAccent,
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('Cancel', style: TextStyle(color: Colors.grey)),
          ),
          ElevatedButton(
            onPressed: () {
              Navigator.pop(ctx);
              _executeOrder();
            },
            style: ElevatedButton.styleFrom(
              backgroundColor: _side == 'BUY'
                  ? Colors.greenAccent
                  : Colors.redAccent,
            ),
            child: const Text(
              'Confirm & Submit',
              style: TextStyle(
                color: Colors.black,
                fontWeight: FontWeight.bold,
              ),
            ),
          ),
        ],
      ),
    );
  }

  Future<void> _executeOrder() async {
    final check = _validateOrderInputs();
    if (!check.valid) {
      _showValidationError(check.error!);
      return;
    }

    setState(() => _isExecuting = true);
    try {
      final res = await _orderRepo.executeOrder(
        symbol: check.symbol!,
        action: _side,
        quantity: check.quantity!,
        orderType: _orderType,
        price: check.price,
        triggerPrice: check.triggerPrice,
        stopLoss: check.stopLoss,
      );

      if (mounted) {
        setState(() => _isExecuting = false);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              'Order Submitted Successfully! Order ID: ${res.orderId}',
            ),
            backgroundColor: Colors.greenAccent,
          ),
        );
        Navigator.pop(context);
      }
    } catch (e) {
      if (mounted) {
        setState(() => _isExecuting = false);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('Order Execution Error: $e'),
            backgroundColor: Colors.redAccent,
          ),
        );
      }
    }
  }

  Widget _confRow(String label, String val, Color col) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 3.0),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Text(label, style: const TextStyle(color: Colors.grey, fontSize: 12)),
          Text(
            val,
            style: TextStyle(
              color: col,
              fontWeight: FontWeight.bold,
              fontSize: 12,
            ),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFF0B0E14),
      appBar: AppBar(
        backgroundColor: const Color(0xFF0B0E14),
        title: const Text(
          'Order Execution Terminal',
          style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
        ),
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _buildSideSelector(),
            const SizedBox(height: 16),
            _buildOrderTypeSelector(),
            const SizedBox(height: 16),
            _buildInputFields(),
            const SizedBox(height: 16),
            _buildRiskMarginSummary(),
            if (_isLiveExecutionBlocked) ...[
              const SizedBox(height: 12),
              Container(
                width: double.infinity,
                padding: const EdgeInsets.all(12),
                decoration: BoxDecoration(
                  color: Colors.amberAccent.withValues(alpha: 0.12),
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(
                    color: Colors.amberAccent.withValues(alpha: 0.4),
                  ),
                ),
                child: const Text(
                  'Live broker order execution is disabled in this view. Use Paper Trade or QA mode with a mock/test repository.',
                  style: TextStyle(color: Colors.amberAccent, fontSize: 12),
                ),
              ),
            ],
            const SizedBox(height: 24),
            SizedBox(
              width: double.infinity,
              height: 50,
              child: ElevatedButton(
                onPressed: (_isExecuting || _isLiveExecutionBlocked)
                    ? null
                    : _showOrderConfirmation,
                style: ElevatedButton.styleFrom(
                  backgroundColor: _side == 'BUY'
                      ? Colors.greenAccent
                      : Colors.redAccent,
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(12),
                  ),
                ),
                child: _isExecuting
                    ? const CircularProgressIndicator(color: Colors.black)
                    : Text(
                        _isLiveExecutionBlocked
                            ? 'LIVE EXECUTION DISABLED'
                            : 'SUBMIT $_side ORDER',
                        style: const TextStyle(
                          color: Colors.black,
                          fontWeight: FontWeight.bold,
                          fontSize: 16,
                        ),
                      ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildSideSelector() {
    return Row(
      children: [
        Expanded(
          child: GestureDetector(
            onTap: () => setState(() => _side = 'BUY'),
            child: Container(
              padding: const EdgeInsets.symmetric(vertical: 12),
              decoration: BoxDecoration(
                color: _side == 'BUY'
                    ? Colors.greenAccent
                    : const Color(0xFF161B22),
                borderRadius: BorderRadius.circular(10),
                border: Border.all(color: Colors.greenAccent),
              ),
              child: Center(
                child: Text(
                  'BUY / LONG',
                  style: TextStyle(
                    color: _side == 'BUY' ? Colors.black : Colors.greenAccent,
                    fontWeight: FontWeight.bold,
                  ),
                ),
              ),
            ),
          ),
        ),
        const SizedBox(width: 12),
        Expanded(
          child: GestureDetector(
            onTap: () => setState(() => _side = 'SELL'),
            child: Container(
              padding: const EdgeInsets.symmetric(vertical: 12),
              decoration: BoxDecoration(
                color: _side == 'SELL'
                    ? Colors.redAccent
                    : const Color(0xFF161B22),
                borderRadius: BorderRadius.circular(10),
                border: Border.all(color: Colors.redAccent),
              ),
              child: Center(
                child: Text(
                  'SELL / SHORT',
                  style: TextStyle(
                    color: _side == 'SELL' ? Colors.white : Colors.redAccent,
                    fontWeight: FontWeight.bold,
                  ),
                ),
              ),
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildOrderTypeSelector() {
    final types = ['MARKET', 'LIMIT', 'SL', 'SL-M'];
    return Row(
      children: types.map((t) {
        final isSel = _orderType == t;
        return Expanded(
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 2.0),
            child: ChoiceChip(
              label: Text(
                t,
                style: TextStyle(
                  fontSize: 10,
                  fontWeight: isSel ? FontWeight.bold : FontWeight.normal,
                ),
              ),
              selected: isSel,
              selectedColor: Colors.blueAccent,
              backgroundColor: const Color(0xFF161B22),
              onSelected: (val) {
                if (val) setState(() => _orderType = t);
              },
            ),
          ),
        );
      }).toList(),
    );
  }

  Widget _buildInputFields() {
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFF161B22),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: Colors.white10),
      ),
      child: Column(
        children: [
          _field('Symbol', _symbolController),
          const SizedBox(height: 10),
          _field('Quantity', _qtyController, isNum: true),
          const SizedBox(height: 10),
          _field('Entry Price (₹)', _priceController, isNum: true),
          if (_orderType == 'SL' || _orderType == 'SL-M') ...[
            const SizedBox(height: 10),
            _field('Trigger Price (₹)', _triggerController, isNum: true),
          ],
          const SizedBox(height: 10),
          _field('Stop Loss (₹)', _slController, isNum: true),
          const SizedBox(height: 10),
          _field(
            'Target (₹) — Unsupported by broker order API',
            _targetController,
            isNum: true,
            enabled: false,
          ),
        ],
      ),
    );
  }

  Widget _field(
    String label,
    TextEditingController ctrl, {
    bool isNum = false,
    bool enabled = true,
  }) {
    return TextField(
      controller: ctrl,
      enabled: enabled,
      onChanged: (_) => setState(() {}),
      keyboardType: isNum ? TextInputType.number : TextInputType.text,
      style: const TextStyle(
        color: Colors.white,
        fontWeight: FontWeight.bold,
        fontSize: 13,
      ),
      decoration: InputDecoration(
        labelText: label,
        labelStyle: const TextStyle(color: Colors.grey, fontSize: 12),
        border: const OutlineInputBorder(),
        contentPadding: const EdgeInsets.symmetric(
          horizontal: 12,
          vertical: 10,
        ),
      ),
    );
  }

  Widget _buildRiskMarginSummary() {
    final qty = int.tryParse(_qtyController.text) ?? 0;
    final price = double.tryParse(_priceController.text) ?? 0.0;
    final sl = double.tryParse(_slController.text) ?? 0.0;
    final notional = price * qty;
    final risk = (price - sl).abs() * qty;

    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: const Color(0xFF161B22),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: Colors.white10),
      ),
      child: Column(
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              const Text(
                'Order Value (Est.):',
                style: TextStyle(color: Colors.grey, fontSize: 11),
              ),
              Text(
                '₹${notional.toStringAsFixed(2)}',
                style: const TextStyle(
                  color: Colors.amberAccent,
                  fontWeight: FontWeight.bold,
                  fontSize: 12,
                ),
              ),
            ],
          ),
          const SizedBox(height: 4),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              const Text(
                'Est. Risk Amount:',
                style: TextStyle(color: Colors.grey, fontSize: 11),
              ),
              Text(
                '₹${risk.toStringAsFixed(2)}',
                style: const TextStyle(
                  color: Colors.redAccent,
                  fontWeight: FontWeight.bold,
                  fontSize: 12,
                ),
              ),
            ],
          ),
          const SizedBox(height: 4),
          const Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                'Broker Margin:',
                style: TextStyle(color: Colors.grey, fontSize: 11),
              ),
              Text(
                'Requires /orders/preview',
                style: TextStyle(
                  color: Colors.white54,
                  fontWeight: FontWeight.bold,
                  fontSize: 11,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}
