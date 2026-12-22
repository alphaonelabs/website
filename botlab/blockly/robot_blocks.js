/**
 * robot_blocks.js — custom Blockly block definitions for robot commands.
 * Plain JS, no ES modules, no build step required.
 * Runs at load time after Blockly is on the page.
 */

/* ── robot_move_forward ──────────────────────────────────────────────── */
Blockly.Blocks['robot_move_forward'] = {
  init: function () {
    this.appendDummyInput()
        .appendField('Move Forward')
        .appendField(new Blockly.FieldNumber(10, 1, 100), 'STEPS')
        .appendField('steps');
    this.setPreviousStatement(true, null);
    this.setNextStatement(true, null);
    this.setColour(210);
    this.setTooltip('Move the robot forward by the given number of steps');
  }
};

/* ── robot_move_backward ─────────────────────────────────────────────── */
Blockly.Blocks['robot_move_backward'] = {
  init: function () {
    this.appendDummyInput()
        .appendField('Move Backward')
        .appendField(new Blockly.FieldNumber(10, 1, 100), 'STEPS')
        .appendField('steps');
    this.setPreviousStatement(true, null);
    this.setNextStatement(true, null);
    this.setColour(210);
    this.setTooltip('Move the robot backward by the given number of steps');
  }
};

/* ── robot_turn_left ─────────────────────────────────────────────────── */
Blockly.Blocks['robot_turn_left'] = {
  init: function () {
    this.appendDummyInput()
        .appendField('Turn Left')
        .appendField(new Blockly.FieldNumber(90, 0, 360), 'DEGREES')
        .appendField('degrees');
    this.setPreviousStatement(true, null);
    this.setNextStatement(true, null);
    this.setColour(120);
    this.setTooltip('Turn the robot left by the given number of degrees');
  }
};

/* ── robot_turn_right ────────────────────────────────────────────────── */
Blockly.Blocks['robot_turn_right'] = {
  init: function () {
    this.appendDummyInput()
        .appendField('Turn Right')
        .appendField(new Blockly.FieldNumber(90, 0, 360), 'DEGREES')
        .appendField('degrees');
    this.setPreviousStatement(true, null);
    this.setNextStatement(true, null);
    this.setColour(120);
    this.setTooltip('Turn the robot right by the given number of degrees');
  }
};

/* ── robot_wait ──────────────────────────────────────────────────────── */
Blockly.Blocks['robot_wait'] = {
  init: function () {
    this.appendDummyInput()
        .appendField('Wait')
        .appendField(new Blockly.FieldNumber(500, 100, 5000), 'MS')
        .appendField('ms');
    this.setPreviousStatement(true, null);
    this.setNextStatement(true, null);
    this.setColour(30);
    this.setTooltip('Pause the robot for the given number of milliseconds');
  }
};

/* ── robot_scan ──────────────────────────────────────────────────────── */
Blockly.Blocks['robot_scan'] = {
  init: function () {
    this.appendDummyInput()
        .appendField('LiDAR Scan');
    this.setPreviousStatement(true, null);
    this.setNextStatement(true, null);
    this.setColour(260);
    this.setTooltip('Perform a LiDAR scan and log the nearest obstacle distance');
  }
};

const robotCommands = new Map([
  ['robot_move_forward', { method: 'moveForward', field: 'STEPS' }],
  ['robot_move_backward', { method: 'moveBackward', field: 'STEPS' }],
  ['robot_turn_left', { method: 'turnLeft', field: 'DEGREES' }],
  ['robot_turn_right', { method: 'turnRight', field: 'DEGREES' }],
  ['robot_wait', { method: 'wait', field: 'MS' }],
  ['robot_scan', { method: 'scan' }],
]);

for (const [type, { method, field }] of robotCommands) {
  javascript.javascriptGenerator.forBlock[type] = function (block) {
    const value = field ? Number(block.getFieldValue(field)) : '';
    const prefix = method === 'wait' ? 'await ' : '';
    return prefix + 'RobotAPI.' + method + '(' + value + ');\n';
  };
}

function readRobotProgram(workspace) {
  const commands = [];
  for (const top of workspace.getTopBlocks(true)) {
    for (let block = top; block; block = block.getNextBlock()) {
      if (!block.isEnabled()) continue;
      const command = robotCommands.get(block.type);
      if (!command) throw new Error('Unknown robot block: ' + block.type);
      const value = command.field ? Number(block.getFieldValue(command.field)) : undefined;
      commands.push({ method: command.method, value });
    }
  }
  return commands;
}
