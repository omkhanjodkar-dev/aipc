import uiautomation as auto
from sys import platform
import keyboard
import pygetwindow as gw
import time
from ollama import chat
from pydantic import BaseModel
from typing import Literal
import pyautogui
import pytesseract
import win32gui


# input: text recognised on screen and its position
# tools: 	move the cursor
# 		left/right click
# 		type through keyboard

# checker: after goal_complete it checks if the goal is actually completed
# planner: plans the steps required to be taken to complete the goal

# technically speaking we should have get_screen_text and get_windows in a separate class which is used by all the classes like aipc, planner etc.

# uiautomation might not work sometimes if the app doesn't expose its tree so keep ocr as fallback, i haven't done that currently

# for each step made by the planner it should also give a verification criteria as in what to check to confirm if the step is completed
# moreover for each step it should also have a situation string which tells us in what situation are you currently, and if you aren't in that situation then it goes to planner again

class tool_output(BaseModel):
	explanation: str
	action: Literal["move_cursor", "left_click", "right_click", "type", "keyboard_shortcut", "single_keyboard_key", "message", "wait_for_seconds", "goal_complete", "step_failed"]
	x: int | None = None
	y: int | None = None
	text: str | None = None
	message: str | None = None
	shortcut: str | None = None
	key: str | None = None
	time_seconds: int | None = None

class step(BaseModel):
	situation: str
	what_to_do: str
	verification_criteria: str

class plan_output(BaseModel):
	explanation: str
	steps: list[step]


class AIPC:
	def __init__(self, system_prompt, model, think: bool = False):
		self.system_prompt = system_prompt
		self.model = model
		self.think = think
		self.goal = "No goal"
		self.plan = []
		self.active = False
		self.history = []

	def set_goal(self, goal):
		self.goal = goal

	def clear_goal(self):
		self.goal = "No goal"

	def get_windows(self):
		windows = [w.title for w in gw.getAllWindows() if w.title.strip()]
		active = gw.getActiveWindow()

		return {
			"open_windows": windows,
			"active_window": active.title if active else None
		}

	def get_screen_text(self):
		screenshot = pyautogui.screenshot()

		data = pytesseract.image_to_data(
			screenshot,
			output_type=pytesseract.Output.DICT
		)

		result = {}

		for i, text in enumerate(data["text"]):
			text = text.strip()

			if not text:
				continue

			x = data["left"][i]
			y = data["top"][i]
			width = data["width"][i]
			height = data["height"][i]

			result[text] = [x, y, [width, height]]

		return result

	def get_active_window_text(self, max_depth=8):
		result = []

		with auto.UIAutomationInitializerInThread():
			window = auto.GetForegroundControl()

			if not window:
				return result

			for control, depth in auto.WalkControl(window, maxDepth=max_depth):
				try:
					rect = control.BoundingRectangle

					if rect.width() <= 0 or rect.height() <= 0:
						continue

					if control.IsOffscreen or control.IsPassword:
						continue

				except Exception:
					continue

				texts = []

				# Control name
				try:
					name = control.Name.strip()
					if name:
						texts.append(name)
				except Exception:
					pass

				# Editable text / input values
				try:
					pattern = control.GetValuePattern()
					if pattern and pattern.Value:
						texts.append(pattern.Value.strip())
				except Exception:
					pass

				# Document and rich text content
				try:
					pattern = control.GetTextPattern()
					if pattern:
						text = pattern.DocumentRange.GetText(-1).strip()
						if text:
							texts.append(text)
				except Exception:
					pass

				# Remove duplicate text within the same element
				texts = list(dict.fromkeys(t for t in texts if t))

				if texts:
					result.append({
						"text": "\n".join(texts),
						"position": [
							rect.left,
							rect.top,
							[rect.width(), rect.height()]
						],
						"depth": depth
					})

		return result

	def output(self):
		screen_text = self.get_active_window_text()
		windows_op = self.get_windows()
		response = chat(think=self.think, model = self.model, messages = [{"role": "system", "content": f"{self.system_prompt}\n\n\nScreen Context: {screen_text}\n\n\nOpen Windows: {windows_op}\n\n\nHistory: {self.history}\n\n\nGoal: {self.goal.what_to_do}\n\n\nSituation: {self.goal.situation}\n\n\nVerification Criteria: {self.goal.verification_criteria}"}], format=tool_output.model_json_schema(), options={"num_ctx": 81920})
		result = tool_output.model_validate_json(response.message.content)
		self.history.append({"role": "assistant", "content": result.model_dump_json()})

		return result

	def tool_calling(self, result):
		act = result.action

		if act == "move_cursor":
			pyautogui.moveTo(result.x, result.y)

		elif act == "left_click":
			pyautogui.click(result.x, result.y, button="left")

		elif act == "right_click":
			pyautogui.click(result.x, result.y, button="right")

		elif act == "type":
			pyautogui.write(result.text)

		elif act == "message":
			print(f"\nAIPC: {result.message}")

		elif act == "keyboard_shortcut":
			keyboard.press_and_release(result.shortcut)

		elif act == "single_keyboard_key":
			keyboard.press_and_release(result.key)

		elif act == "goal_complete":
			print("\nGoal completed!")
			self.stop()


	def stop(self):
		self.active = False


	def start(self):
		self.active = True

		while self.active:
			result = self.output()
			self.tool_calling(result)
			print(result.model_dump_json())
			# time.sleep(10)


class Planner:
	def __init__(self, system_prompt, model, think: bool = False):
		self.system_prompt = system_prompt
		self.model = model
		self.think = think

	def get_windows(self):
		windows = [w.title for w in gw.getAllWindows() if w.title.strip()]
		active = gw.getActiveWindow()

		return {
			"open_windows": windows,
			"active_window": active.title if active else None
		}

	def get_screen_text(self):
		screenshot = pyautogui.screenshot()

		data = pytesseract.image_to_data(
			screenshot,
			output_type=pytesseract.Output.DICT
		)

		result = {}

		for i, text in enumerate(data["text"]):
			text = text.strip()

			if not text:
				continue

			x = data["left"][i]
			y = data["top"][i]
			width = data["width"][i]
			height = data["height"][i]

			result[text] = [x, y, [width, height]]

		return result

	def get_active_window_text(self, max_depth=8):
		result = []

		with auto.UIAutomationInitializerInThread():
			window = auto.GetForegroundControl()

			if not window:
				return result

			for control, depth in auto.WalkControl(window, maxDepth=max_depth):
				try:
					rect = control.BoundingRectangle

					if rect.width() <= 0 or rect.height() <= 0:
						continue

					if control.IsOffscreen or control.IsPassword:
						continue

				except Exception:
					continue

				texts = []

				# Control name
				try:
					name = control.Name.strip()
					if name:
						texts.append(name)
				except Exception:
					pass

				# Editable text / input values
				try:
					pattern = control.GetValuePattern()
					if pattern and pattern.Value:
						texts.append(pattern.Value.strip())
				except Exception:
					pass

				# Document and rich text content
				try:
					pattern = control.GetTextPattern()
					if pattern:
						text = pattern.DocumentRange.GetText(-1).strip()
						if text:
							texts.append(text)
				except Exception:
					pass

				# Remove duplicate text within the same element
				texts = list(dict.fromkeys(t for t in texts if t))

				if texts:
					result.append({
						"text": "\n".join(texts),
						"position": [
							rect.left,
							rect.top,
							[rect.width(), rect.height()]
						],
						"depth": depth
					})

		return result

	def output(self, user_prompt):
		screen_text = self.get_active_window_text()
		windows_op = self.get_windows()
		response = chat(think=self.think, model = self.model, messages = [{"role": "system", "content": f"{self.system_prompt}\n\n\nSystem Platform: {platform}\n\n\nOpen Windows: {windows_op}"}, {"role": "user", "content": f"{user_prompt}"}], format=plan_output.model_json_schema(), options={"num_ctx": 81920}) # removed \n\n\nScreen Context: {screen_text} for the time being
		result = plan_output.model_validate_json(response.message.content)

		return result




# aipc = AIPC(system_prompt, "gemma4:12b")
# aipc.set_goal("open notepad")
# aipc.start()

# fetching sys prompts for the planner and aipc
with open("system_prompt_planner1.txt", "r") as f:
	system_prompt_planner1 = f.read()
with open("system_prompt.txt", "r") as f:
	system_prompt = f.read()

planner = Planner(system_prompt = system_prompt_planner1, model = "gemma4:12b", think = True)
response = planner.output(user_prompt = input("Enter a prompt: "))
plan = response.steps
print(response)
for step in plan:
	aipc = AIPC(system_prompt = system_prompt, model = "gemma4:12b", think = True)
	aipc.set_goal(step)
	print(aipc.goal)
	aipc.start()